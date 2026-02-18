from sentence_transformers import SentenceTransformer
from psycopg2 import pool
import psycopg2.extensions
from flask import Flask, request, jsonify, render_template
from flask_cors import CORS
from werkzeug.utils import secure_filename
import fitz
import json
import os
import re
import requests
import numpy as np
from datetime import datetime
from dotenv import load_dotenv
import google.generativeai as genai


# โหลดค่าตัวแปรจากไฟล์ .env
load_dotenv()

# กำหนดค่า Gemini AI
# GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
MODEL_NAME = "models/gemini-2.5-flash"
genai.configure(api_key="AIzaSyDmo4osODtFDMlRbRvRpCqnn1qUVnmXeDU")
model_gemini = genai.GenerativeModel(MODEL_NAME)

# โหลดโมเดล embedding
# model = SentenceTransformer('paraphrase-multilingual-MiniLM-L12-v2')

# โหลด model ที่ดีกว่าสำหรับภาษาไทย
model = SentenceTransformer("BAAI/bge-m3")

# เชื่อมต่อ PostgreSQL
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "postgres")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "1234")

conn_pool = pool.SimpleConnectionPool(
    1, 10,
    host=os.getenv("DB_HOST", "localhost"),
    port=os.getenv("DB_PORT", 5432),
    user=os.getenv("DB_USER", "postgres"),
    password=os.getenv("DB_PASSWORD", "1234"),
    database=os.getenv("DB_NAME", "postgres")
)
# UPLOAD_FOLDER = os.path.abspath("D:/WorkshopUdru/LLM_UDRU_PRO/BackEnd/doc")
UPLOAD_FOLDER = os.path.abspath("doc")
# UPLOAD_FOLDER = os.path.abspath("/opt/BackEnd-main/doc")

app = Flask(__name__)
CORS(
    app,
    origins=["http://localhost:4200"],
)

# ===============================
# 1. ปรับปรุงการสร้างตาราง
# ===============================


@app.route("/create_tables", methods=["POST"])
def create_tables():
    # Log 1: เริ่มต้นฟังก์ชัน
    print("--- [LOG] Starting /create_tables endpoint ---")

    conn = None
    try:
        # Log 2: พยายามดึง Connection จาก Pool
        print("[LOG] Attempting to get connection from pool...")
        conn = conn_pool.getconn()
        # Log 3: ดึง Connection ได้สำเร็จ
        print("[LOG] Successfully obtained connection.")

        with conn.cursor() as cur:
            # Log 4: เริ่ม DROP ตารางเก่า
            print("[LOG] Dropping existing tables (if any)...")
            cur.execute("DROP TABLE IF EXISTS document_vectors CASCADE;")
            cur.execute("DROP TABLE IF EXISTS documents CASCADE;")
            cur.execute("DROP TABLE IF EXISTS chats CASCADE;")
            cur.execute("DROP TABLE IF EXISTS chat_sources CASCADE;")
            print("[LOG] Old tables dropped.")

            # Log 5: เริ่ม CREATE ตารางใหม่
            print("[LOG] Creating new chat_sources table...")
            cur.execute(
                """
                CREATE TABLE chat_sources (
                    id SERIAL PRIMARY KEY,
                    source_name TEXT NOT NULL
                );
                """
            )

            print("[LOG] Creating new chats table...")
            cur.execute(
                """
                CREATE TABLE chats (
                    id SERIAL PRIMARY KEY,
                    sender TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    source_id INTEGER REFERENCES chat_sources(id) ON DELETE SET NULL
                );
                """
            )

            print("[LOG] Creating index on chats(timestamp)...")
            cur.execute("CREATE INDEX idx_chats_timestamp ON chats(timestamp);")

            print("[LOG] Creating new documents table...")
            cur.execute(
                """
                CREATE TABLE documents (
                    id SERIAL PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    is_active BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    file_size INTEGER,
                    total_chunks INTEGER DEFAULT 0
                );
                """
            )

            print("[LOG] Creating new document_vectors table...")
            cur.execute(
                """
                CREATE TABLE document_vectors (
                    id SERIAL PRIMARY KEY,
                    document_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
                    context TEXT NOT NULL,
                    embedding vector(1024),
                    chunk_index INTEGER,
                    page_number INTEGER,
                    chunk_length INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (document_id, chunk_index)
                );
                """
            )

            # Log 6: สร้าง Index
            print("[LOG] Creating vector and column indexes...")
            cur.execute(
                "CREATE INDEX ON document_vectors USING ivfflat (embedding vector_cosine_ops);"
            )
            cur.execute(
                "CREATE INDEX idx_doc_vectors_doc_id ON document_vectors(document_id);"
            )
            cur.execute(
                "CREATE INDEX idx_doc_vectors_chunk_idx ON document_vectors(chunk_index);"
            )

        # Log 7: ทำการ Commit
        print("[LOG] Committing changes...")
        conn.commit()
        print("--- [LOG] Tables committed successfully. Sending response. ---")
        return jsonify({"status": "success", "message": "Tables created successfully"})

    except Exception as e:
        # Log 8: บันทึกข้อผิดพลาด
        print(f"!!! [ERROR] An exception occurred: {str(e)} !!!")
        if conn:
            print("[LOG] Rolling back transaction.")
            conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

    finally:
        if conn:
            # Log 9: คืน Connection สู่ Pool
            print("[LOG] Returning connection to pool.")
            conn_pool.putconn(conn)
        print("--- [LOG] Function finished. ---")


# ===============================
# 2. ปรับปรุงการแบ่ง chunk
# ===============================


def smart_split_text(text, chunk_size=500, overlap_size=150):
    """แบ่งข้อความอย่างชาญฉลาด โดยพิจารณาประโยคและย่อหน้า"""

    # ทำความสะอาดข้อความ
    text = re.sub(r"\s+", " ", text.strip())

    # แบ่งตามย่อหน้าก่อน
    paragraphs = text.split("\n\n")
    chunks = []
    current_chunk = ""

    for paragraph in paragraphs:
        # ถ้าย่อหน้าเดียวยาวเกินไป ให้แบ่งต่อ
        if len(paragraph) > chunk_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            # แบ่งย่อหน้ายาวตามประโยค
            sentences = re.split(r"[.!?]\s+", paragraph)
            temp_chunk = ""

            for sentence in sentences:
                if len(temp_chunk + sentence) <= chunk_size:
                    temp_chunk += sentence + ". "
                else:
                    if temp_chunk:
                        chunks.append(temp_chunk.strip())
                    temp_chunk = sentence + ". "

            if temp_chunk:
                current_chunk = temp_chunk

        # ถ้าเพิ่มย่อหน้านี้แล้วไม่เกินขนาด
        elif len(current_chunk + paragraph) <= chunk_size:
            current_chunk += paragraph + "\n\n"

        # ถ้าเกินขนาดแล้ว ให้เก็บ chunk เดิมและเริ่มใหม่
        else:
            if current_chunk:
                chunks.append(current_chunk.strip())
            current_chunk = paragraph + "\n\n"

    # เพิ่ม chunk สุดท้าย
    if current_chunk:
        chunks.append(current_chunk.strip())

    # เพิ่ม overlap
    final_chunks = []
    for i, chunk in enumerate(chunks):
        if i > 0 and overlap_size > 0:
            # เพิ่มส่วนท้ายของ chunk ก่อนหน้า
            prev_chunk = chunks[i - 1]
            overlap_text = (
                prev_chunk[-overlap_size:]
                if len(prev_chunk) > overlap_size
                else prev_chunk
            )
            chunk = overlap_text + " " + chunk

        final_chunks.append(chunk)

    return final_chunks


# ===============================
# 3. ปรับปรุงการ import ข้อมูล
# ===============================


def import_json_data(file_path):
    filename = os.path.basename(file_path)
    conn = conn_pool.getconn()
    try:
        with conn.cursor() as cur:
            # Insert หรือ update document
            cur.execute(
                """
                INSERT INTO documents (filename, created_at)
                VALUES (%s, %s)
                ON CONFLICT (filename) DO UPDATE SET
                    created_at = EXCLUDED.created_at
                RETURNING id
                """,
                (filename, datetime.now()),
            )
            doc_row = cur.fetchone()
            document_id = doc_row[0]

            # ลบ vectors เก่าถ้ามี
            cur.execute(
                "DELETE FROM document_vectors WHERE document_id = %s", (document_id,)
            )

            chunk_count = 0
            with open(file_path, "r", encoding="utf-8") as f:
                for line_num, line in enumerate(f):
                    if line.strip():
                        try:
                            data = json.loads(line)
                            context = data["context"]
                            page_number = data.get("page_number", 1)

                            # สร้าง embedding
                            embedding = model.encode(context).tolist()

                            cur.execute(
                                """
                                INSERT INTO document_vectors 
                                (document_id, context, embedding, chunk_index, page_number, chunk_length, created_at)
                                VALUES (%s, %s, %s::vector, %s, %s, %s, %s)
                                """,
                                (
                                    document_id,
                                    context,
                                    embedding,
                                    line_num,
                                    page_number,
                                    len(context),
                                    datetime.now(),
                                ),
                            )
                            chunk_count += 1

                        except json.JSONDecodeError as e:
                            print(f"Error decoding JSON line {line_num}: {e}")
                        except Exception as e:
                            print(f"Error inserting data line {line_num}: {e}")

            # อัพเดท total_chunks
            cur.execute(
                "UPDATE documents SET total_chunks = %s WHERE id = %s",
                (chunk_count, document_id),
            )

        conn.commit()
        print(f"Successfully imported {chunk_count} chunks for {filename}")

    except Exception as e:
        print(f"Database error: {e}")
        conn.rollback()
    finally:
        conn_pool.putconn(conn)


# ===============================
# 4. ปรับปรุงการ extract PDF
# ===============================


def extract_text_from_pdf(file_bytes):
    """Extract text with page information"""
    text_data = []
    pdf_document = fitz.open(stream=file_bytes, filetype="pdf")

    for page_num in range(pdf_document.page_count):
        page = pdf_document.load_page(page_num)
        text = page.get_text() # type: ignore

        if text.strip():  # เฉพาะหน้าที่มีข้อความ
            text_data.append({"page": page_num + 1, "text": text.strip()})

    pdf_document.close()
    return text_data


# ===============================
# 5. ปรับปรุง upload file
# ===============================


@app.route("/uploadFile", methods=["POST"])
def upload_file():
    if request.method == "POST":
        try:
            uploaded_file = request.files.get("file")
            if not uploaded_file:
                return jsonify({"status": "error", "message": "No file uploaded."}), 400

            filename = secure_filename(uploaded_file.filename) # type: ignore
            file_extension = filename.rsplit(".", 1)[-1].lower()
            file_bytes = uploaded_file.read()

            if file_extension == "pdf":
                pages_data = extract_text_from_pdf(file_bytes)
            else:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "Unsupported file format. Only PDF files are supported.",
                        }
                    ),
                    400,
                )

            # รวมข้อความทั้งหมดและแบ่ง chunk อย่างชาญฉลาด
            all_chunks = []
            for page_data in pages_data:
                page_text = page_data["text"]
                page_num = page_data["page"]

                # แบ่ง chunk สำหรับแต่ละหน้า
                chunks = smart_split_text(page_text, chunk_size=1500, overlap_size=150)

                for chunk in chunks:
                    if len(chunk.strip()) > 50:  # เฉพาะ chunk ที่มีความยาวเพียงพอ
                        all_chunks.append(
                            {"context": chunk.strip(), "page_number": page_num}
                        )

            if not all_chunks:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "No meaningful data extracted from file.",
                        }
                    ),
                    400,
                )

            # บันทึกเป็น JSONL
            base_name = filename.rsplit(".", 1)[0]
            output_path = os.path.join(UPLOAD_FOLDER, f"{base_name}.jsonl")

            with open(output_path, "w", encoding="utf-8") as f:
                for item in all_chunks:
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")

            # Import เข้าฐานข้อมูล
            import_json_data(output_path)

            return (
                jsonify(
                    {
                        "status": "success",
                        "message": f"File '{filename}' processed and saved.",
                        "saved_jsonl": f"{base_name}.jsonl",
                        "total_chunks": len(all_chunks),
                        "total_pages": len(pages_data),
                    }
                ),
                200,
            )

        except Exception as e:
            return (
                jsonify({"status": "error", "message": f"An error occurred: {str(e)}"}),
                500,
            )

    return (
        jsonify(
            {
                "status": "error",
                "message": "Invalid request method or no file uploaded!",
            }
        ),
        400,
    )


# ===============================
# 6. ปรับปรุงการค้นหา - Hybrid Search
# ===============================


def hybrid_search(query, top_k=5, min_similarity=0.2):
    """ค้นหาแบบ Hybrid: Vector + Keyword + Reranking"""
    conn = conn_pool.getconn()
    try:
        with conn.cursor() as cur:
            # ดึง active documents
            cur.execute("SELECT id FROM documents WHERE is_active = TRUE")
            document_ids = [row[0] for row in cur.fetchall()]

            if not document_ids:
                return []

            # 1. Vector Search
            query_embedding = model.encode(query).tolist()
            cur.execute(
                """
                SELECT 
                    dv.context,
                    dv.page_number,
                    dv.chunk_index,
                    d.filename,
                    1 - (dv.embedding <=> %s::vector) AS similarity
                FROM document_vectors dv
                JOIN documents d ON dv.document_id = d.id
                WHERE dv.document_id = ANY(%s)
                  AND (dv.embedding <=> %s::vector) <= %s
                ORDER BY similarity DESC
                LIMIT %s
                """,
                (
                    query_embedding,
                    document_ids,
                    query_embedding,
                    1 - min_similarity,
                    top_k,
                ),
            )

            vector_results = cur.fetchall()

            # 2. Keyword Search (BM25-like)
            query_words = query.lower().split()
            keyword_scores = {}

            for i, (context, page_num, chunk_idx, filename, vec_sim) in enumerate(
                vector_results
            ):
                context_lower = context.lower()

                # คำนวณ keyword score
                keyword_score = 0
                for word in query_words:
                    if word in context_lower:
                        # TF-IDF like scoring
                        tf = context_lower.count(word)
                        keyword_score += tf * (1 + np.log(1 + tf))

                # Normalize keyword score
                if len(context) > 0:
                    keyword_score = keyword_score / len(context.split())

                keyword_scores[i] = keyword_score

            # 3. Combine scores
            final_results = []
            for i, (context, page_num, chunk_idx, filename, vec_sim) in enumerate(
                vector_results
            ):
                keyword_score = keyword_scores.get(i, 0)

                # Weighted combination
                final_score = (0.7 * vec_sim) + (0.3 * keyword_score)

                final_results.append(
                    {
                        "context": context,
                        "page_number": page_num,
                        "chunk_index": chunk_idx,
                        "filename": filename,
                        "vector_similarity": round(vec_sim, 4),
                        "keyword_score": round(keyword_score, 4),
                        "final_score": round(final_score, 4),
                    }
                )

            # เรียงตาม final_score
            final_results.sort(key=lambda x: x["final_score"], reverse=True)

            return final_results[:top_k]

    finally:
        conn_pool.putconn(conn)


# ===============================
# 7. ปรับปรุง Prompt Engineering
# ===============================


def build_enhanced_prompt(query, search_results):
    """สร้าง prompt สำหรับ LLM ที่ตอบคำถามอย่างชาญฉลาดด้วยข้อมูลอ้างอิง"""

    if not search_results:
        return f"""
คำถาม: {query}

ข้อมูล: ไม่พบข้อมูลที่เกี่ยวข้อง

คำตอบ: ขออภัย ไม่พบข้อมูลที่เกี่ยวข้องกับคำถามของคุณในฐานข้อมูล กรุณาลองถามคำถามใหม่หรือตรวจสอบว่าได้อัปโหลดเอกสารที่เกี่ยวข้องแล้วหรือไม่
"""

    # รวบรวม context ที่เกี่ยวข้อง
    context_parts = []
    for i, result in enumerate(search_results[:3], 1):  # ใช้แค่ top 3
        context_parts.append(
            f"🔹 [ผลลัพธ์ที่ {i}] จากไฟล์ **{result['filename']}**, หน้า {result['page_number']} "
            f"(คะแนนความเกี่ยวข้อง: {result['final_score']:.2f})\n{result['context']}"
        )

    context_text = "\n\n".join(context_parts)

    # Prompt
    prompt = f"""คุณเป็นผู้ช่วยอัจฉริยะที่มีความสามารถในการวิเคราะห์คำถามและสืบค้นข้อมูลจากเอกสาร
โปรดทำตามขั้นตอนดังนี้:

1. วิเคราะห์ว่าคำถามต้องการข้อมูลอะไร
2. ตรวจสอบข้อมูลจากเอกสารอ้างอิงด้านล่างอย่างละเอียด
3. ตอบคำถามอย่างชัดเจนโดยใช้ข้อมูลจากเอกสารเท่านั้น
4. หากไม่พบข้อมูลเพียงพอ ให้ตอบว่า "ไม่มีข้อมูลเพียงพอ"
5. ตอบเป็นภาษาไทยที่กระชับ ชัดเจน และเข้าใจง่าย
6. อ้างอิงแหล่งข้อมูลด้วยรูปแบบ (ชื่อไฟล์, หน้า)

คำถาม:
{query}

ข้อมูลอ้างอิง:
{context_text}

คำตอบ:"""

    return prompt


# ===============================
# 8. ปรับปรุงการประมวลผล LLM
# ===============================

# def process_with_ollama_enhanced(query, search_results):
#     """ประมวลผลด้วย Ollama แบบปรับปรุง"""
#     try:
#         prompt = build_enhanced_prompt(query, search_results)

#         ollama_url = "http://localhost:11434/generate"
#         payload = {
#             "model": "llama3.2:3b",
#             "prompt": prompt,
#             "stream": False,
#             "options": {
#                 "temperature": 0.1,
#                 "top_p": 0.9,
#                 "num_predict": 1024,
#                 "num_thread": 6,         # จำนวน threads ตาม CPU
#                 "num_ctx": 4096,         # context window สูงสุดที่โมเดลรองรับ

#                 # ใช้ RAM มากขึ้น
#                 "num_batch": 1024,       # เพิ่ม batch size เพื่อประมวลผลมากขึ้นในแต่ละรอบ
#                 "num_keep": 64,          # เก็บ token มากขึ้นใน memory
#                 "mlock": True,           # ล็อค model ใน RAM
#                 "use_mlock": True,       # ล็อค memory pages
#                 "use_mmap": True,        # memory mapping ช่วยโหลด model เร็วขึ้น
#                 "vocab_only": False,     # โหลดทั้งโมเดล ไม่แค่ vocab
#                 "low_vram": False,       # ไม่ optimize สำหรับ low-end
#                 "logits_all": False,     # ไม่ต้องเก็บ logits ทุกตัว (ประหยัดได้บ้าง)

#                 # CPU only
#                 "num_gpu": 0,
#                 "main_gpu": -1,
#                 "num_gqa": 1,
#                 "f16_kv": True,          # key-value cache แบบ 16-bit (ไม่เปิดจะใช้ RAM มากเกินจำเป็น)

#                 # NUMA (ถ้ามีหลาย CPU node)
#                 "numa": True,

#                 # RoPE settings ปกติ
#                 "rope_freq_base": 10000.0,
#                 "rope_freq_scale": 1.0
#             }
#         }

#         response = requests.post(ollama_url, json=payload, timeout=1800)
#         response.raise_for_status()

#         response_data = response.json()
#         answer = response_data.get("response", "ไม่ได้รับคำตอบจากโมเดล")

#         return answer

#     except requests.exceptions.Timeout:
#         return "การประมวลผลใช้เวลานานเกินไป กรุณาลองใหม่"
#     except requests.exceptions.RequestException as e:
#         return f"เกิดข้อผิดพลาดในการเชื่อมต่อกับโมเดล: {str(e)}"
#     except Exception as e:
#         return f"เกิดข้อผิดพลาดในการประมวลผล: {str(e)}"


def process_with_gemini(query, search_results):
    """ส่งผลลัพธ์ไปยัง Gemini สำหรับสรุปและวิเคราะห์ผลลัพธ์"""
    try:
        if not search_results:
            print("\n⚠️ ไม่มีข้อมูลจากการค้นหา ไม่สามารถประมวลผลได้")
            return "ไม่พบข้อมูลที่เกี่ยวข้อง"

        # สร้างข้อความ prompt จากผลลัพธ์ - ปรับให้รองรับ structure ที่แท้จริง
        results_text = []
        for idx, res in enumerate(search_results, 1):
            # ใช้ final_score แทน similarity ถ้ามี
            score = res.get("final_score", res.get("similarity", 0)) * 100
            content = res.get("context", res.get("content", ""))
            filename = res.get("filename", "Unknown")
            page = res.get("page_number", "-")

            result_item = f"""[ผลลัพธ์ที่ {idx}]
                            ความเกี่ยวข้อง: {score:.1f}%
                            แหล่งที่มา: {filename} (หน้า {page})
                            เนื้อหา: {content}"""

            results_text.append(result_item)

        results_text = "\n\n".join(results_text)

        prompt = f"""คุณเป็นผู้ช่วยตอบคำถามที่ชาญฉลาดและให้ข้อมูลที่แม่นยำ

                    คำถามของผู้ใช้: "{query}"

                    ข้อมูลที่เกี่ยวข้องจากฐานข้อมูล:
                    {results_text}

                    คำแนะนำในการตอบ:
                    1. ตอบคำถามโดยตรงและชัดเจน อิงจากข้อมูลที่ให้มา
                    2. ใช้ภาษาที่เป็นธรรมชาติและเข้าใจง่าย
                    3. หากข้อมูลมีตัวเลขหรือสถิติ ให้ระบุชัดเจน
                    4. หากข้อมูลไม่เพียงพอหรือไม่สามารถตอบได้ ให้บอกตรงๆ และแนะนำว่าควรหาข้อมูลเพิ่มจากแหล่งใด
                    5. ตอบเป็นภาษาไทยที่สุภาพและเป็นมิตร

                    โปรดให้คำตอบในรูปแบบ:

                    📌 **คำตอบ:**
                    [ตอบคำถามโดยตรง]

                    📊 **รายละเอียดเพิ่มเติม:**
                    [ข้อมูลสนับสนุนหรือรายละเอียดที่น่าสนใจ (ถ้ามี)]

                    💡 **หมายเหตุ:**
                    [ข้อมูลเสริมหรือข้อควรระวัง (ถ้ามี)]
                    """

        # ส่งไปยัง Gemini
        print(f"\n{'='*80}")
        print(f"🤖 กำลังประมวลผลด้วย Gemini AI...")
        print(f"📝 Query: {query}")
        print(f"📊 จำนวนผลลัพธ์: {len(search_results)}")
        print(f"{'='*80}\n")

        response = model_gemini.generate_content(prompt)

        # ตรวจสอบว่ามีคำตอบหรือไม่
        if response and hasattr(response, "text") and response.text:
            answer = response.text.strip()
            print("=" * 80)
            print("✨ คำตอบจาก Gemini AI")
            print("=" * 80)
            print(answer)
            print("=" * 80)
            return answer
        else:
            print("⚠️ Gemini ไม่สามารถสร้างคำตอบได้")
            # ตรวจสอบว่ามี block หรือ safety ratings หรือไม่
            if hasattr(response, "prompt_feedback"):
                print(f"Prompt Feedback: {response.prompt_feedback}")
            if hasattr(response, "candidates"):
                print(f"Candidates: {response.candidates}")
            return "ไม่สามารถประมวลผลข้อมูลได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง"

    except Exception as e:
        error_msg = f"เกิดข้อผิดพลาดในการประมวลผลด้วย Gemini: {str(e)}"
        print(f"\n❌ {error_msg}")
        import traceback

        print(traceback.format_exc())
        return f"เกิดข้อผิดพลาดในการประมวลผล: {str(e)}"


@app.route("/generate", methods=["POST"])
def generate():
    """API endpoint สำหรับค้นหาและสร้างคำตอบด้วย AI"""
    try:
        # ตรวจสอบ Content-Type
        if not request.is_json:
            return (
                jsonify(
                    {"error": "Content-Type ต้องเป็น application/json", "status": "error"}
                ),
                400,
            )

        data = request.get_json()

        # ตรวจสอบ request body
        if not data:
            return jsonify({"error": "ไม่พบข้อมูล request body", "status": "error"}), 400

        query = data.get("query", "").strip()

        if not query:
            return jsonify({"error": "กรุณาระบุคำค้นหา", "status": "error"}), 400

        print(f"\n{'='*80}")
        print(f"🔍 รับคำค้นหา: {query}")
        print(f"{'='*80}\n")

        # ใช้ hybrid search
        search_results = hybrid_search(query, top_k=5, min_similarity=0.2)

        if search_results and len(search_results) > 0:
            print(f"✅ พบผลลัพธ์ {len(search_results)} รายการ")

            # ประมวลผลด้วย LLM
            llm_response = process_with_gemini(query, search_results)
            # llm_response = process_with_ollama_enhanced(query, search_results)
            
            # ตรวจสอบว่า llm_response ไม่ใช่ None
            if llm_response is None:
                llm_response = "ไม่สามารถสร้างคำตอบได้ กรุณาลองใหม่อีกครั้ง"

            return (
                jsonify(
                    {
                        "query": query,
                        "search_results": search_results,
                        "summary": llm_response,
                        "total_results": len(search_results),
                        "status": "success",
                    }
                ),
                200,
            )

        print("⚠️ ไม่พบผลลัพธ์ที่ตรงกับเกณฑ์")
        return (
            jsonify(
                {
                    "query": query,
                    "search_results": [],
                    "summary": "ไม่พบข้อมูลที่เกี่ยวข้องกับคำถามของคุณ กรุณาตรวจสอบว่าได้เปิดใช้งานเอกสารที่เกี่ยวข้องแล้วหรือไม่",
                    "total_results": 0,
                    "status": "no_results",
                }
            ),
            200,
        )

    except Exception as e:
        error_msg = f"Error in /generate endpoint: {str(e)}"
        print(f"\n❌ {error_msg}")
        import traceback

        print(traceback.format_exc())

        return (
            jsonify(
                {"error": "เกิดข้อผิดพลาดในระบบ", "details": str(e), "status": "error"}
            ),
            500,
        )


@app.route("/list_doc", methods=["GET"])
def list_doc():
    conn = None
    try:
        conn = conn_pool.getconn()

        if conn.closed != 0:
            return (
                jsonify(
                    {"status": "error", "message": "Database connection is closed"}
                ),
                500,
            )

        if conn.status == psycopg2.extensions.STATUS_IN_TRANSACTION:
            conn.rollback()

        with conn.cursor() as cur:
            cur.execute("SELECT id, filename, is_active FROM documents ORDER BY id;")
            rows = cur.fetchall()
            documents = [
                {"id": row[0], "filename": row[1], "is_active": row[2]} for row in rows
            ]

        return jsonify({"status": "success", "documents": documents})

    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

    finally:
        if conn:
            conn_pool.putconn(conn)


@app.route("/save_chat", methods=["POST"])
def save_chat():
    data = request.get_json()

    if isinstance(data, dict):
        data = [data]
    elif not isinstance(data, list):
        return jsonify({"status": "error", "message": "Invalid input format"}), 400

    conn = None
    try:
        conn = conn_pool.getconn()
        cur = conn.cursor()

        # หาชื่อจาก chat แรกของ sender = user ถ้าไม่มี source_name
        default_source_name = None
        for chat in data:
            if not chat.get("source_name") and chat.get("sender") == "user":
                default_source_name = chat.get("content")[:100]  # type: ignore # จำกัดความยาวไว้หน่อย
                break

        for chat in data:
            sender = chat.get("sender")
            content = chat.get("content")
            source_name = chat.get("source_name")

            # ถ้าไม่มี source_name หรือเป็นค่าว่างให้ใช้ default_source_name
            if not source_name or source_name.strip() == "":
                source_name = default_source_name or "Unnamed Source"

            # หา source_id จากชื่อ source_name
            cur.execute(
                "SELECT id FROM chat_sources WHERE source_name = %s", (source_name,)
            )
            result = cur.fetchone()
            if result:
                source_id = result[0]
            else:
                # ถ้าไม่มีให้เพิ่ม chat_sources ใหม่
                cur.execute(
                    "INSERT INTO chat_sources (source_name) VALUES (%s) RETURNING id",
                    (source_name,),
                )
                source_id = cur.fetchone()[0]

            # แปลง timestamp
            timestamp_str = chat.get("timestamp")
            if timestamp_str:
                try:
                    timestamp = datetime.datetime.fromisoformat( # type: ignore
                        timestamp_str.replace("Z", "+00:00")
                    )
                except Exception:
                    timestamp = datetime.datetime.utcnow() # type: ignore
            else:
                timestamp = datetime.datetime.utcnow() # type: ignore

            # บันทึก chat
            cur.execute(
                """
                INSERT INTO chats (sender, content, timestamp, source_id)
                VALUES (%s, %s, %s, %s)
                """,
                (sender, content, timestamp, source_id),
            )

        conn.commit()
        cur.close()
        return jsonify({"status": "success"}), 200

    except Exception as e:
        print("Error:", e)
        if conn:
            conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

    finally:
        if conn:
            conn_pool.putconn(conn)


@app.route("/get_chat_sources", methods=["GET"])
def get_chat_sources():
    conn = None
    try:
        conn = conn_pool.getconn()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, source_name
                FROM chat_sources
                ORDER BY id
                """
            )
            rows = cur.fetchall()
        return jsonify(
            [
                {
                    "id": r[0],
                    "source_name": r[1],
                }
                for r in rows
            ]
        )
    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn_pool.putconn(conn)


@app.route("/get_chats_by_source/<int:source_id>", methods=["GET"])
def get_chats_by_source(source_id):
    conn = None
    try:
        conn = conn_pool.getconn()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT chats.sender, chats.content, chats.timestamp, chat_sources.source_name
                FROM chats
                LEFT JOIN chat_sources ON chats.source_id = chat_sources.id
                WHERE chat_sources.id = %s
                ORDER BY chats.timestamp
                """,
                (source_id,),
            )
            rows = cur.fetchall()
        return jsonify(
            [
                {
                    "sender": r[0],
                    "content": r[1],
                    "timestamp": r[2].isoformat(),
                    "source_name": r[3],
                }
                for r in rows
            ]
        )
    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn_pool.putconn(conn)


@app.route("/update_status", methods=["PUT"])
def update_document_status():
    data = request.get_json()
    filenames = data.get("files", [])
    is_active = data.get("is_active")

    if is_active is None:
        return jsonify({"error": "No is_active status provided."}), 400

    try:
        conn = conn_pool.getconn()
        cur = conn.cursor()

        if filenames:
            # 1. อัพเดต filenames ที่ส่งมาให้เป็น is_active ตามที่ระบุ
            placeholders_in = ",".join(["%s"] * len(filenames))
            query_in = f"""
                UPDATE documents
                SET is_active = %s
                WHERE filename IN ({placeholders_in})
            """
            cur.execute(query_in, [is_active] + filenames)

            # 2. อัพเดต filenames ที่ไม่อยู่ใน list ให้เป็น False
            placeholders_not_in = ",".join(["%s"] * len(filenames))
            query_not_in = f"""
                UPDATE documents
                SET is_active = FALSE
                WHERE filename NOT IN ({placeholders_not_in})
            """
            cur.execute(query_not_in, filenames)

        else:
            # ถ้าไม่มี filenames ให้ set ทุก record เป็น FALSE
            query_all_false = """
                UPDATE documents
                SET is_active = FALSE
            """
            cur.execute(query_all_false)

        conn.commit()
        cur.close()
        return jsonify({"message": "Status updated successfully."})

    except Exception as e:
        return jsonify({"error": str(e)}), 500

    finally:
        if conn: # type: ignore
            conn_pool.putconn(conn)


# ตั้งค่าตามที่คุณได้รับจาก LINE Developers
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("RzyW1tcUqICYjhD0HkbMD/t3qECnNCJoX84VY1AE2oVj0W52FOeMSggRA+2QOnrxPGrDKjtUPTK7gyUm8z8576jk9A2g57quJR+vMGuM58MTc0u20A/zB7TmSZi5DWzE3JJ9/znaO3WL7WcCOXIfxgdB04t89/1O/w1cDnyilFU=")
LINE_CHANNEL_SECRET = os.getenv("c15ea2a837551bcd91922fade7344e98")


@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        payload = request.json
        print(f"📨 Received payload: {payload}")
        
        events = payload.get("events", []) # type: ignore
        print(f"📋 Number of events: {len(events)}")

        for event in events:
            print(f"🔍 Processing event: {event.get('type')}")
            
            if event["type"] == "message" and event["message"]["type"] == "text":
                reply_token = event["replyToken"]
                user_text = event["message"]["text"]
                
                print(f"💬 User message: {user_text}")
                print(f"🎫 Reply token: {reply_token}")

                # ค้นหาเฉพาะในไฟล์ที่ระบุ
                search_results = hybrid_search(user_text, top_k=5, min_similarity=0.2)
                
                if search_results:
                    print(f"✅ Found {len(search_results)} results")
                    ollama_summary = process_with_gemini(user_text, search_results)
                    # ollama_summary = process_with_ollama_enhanced(user_text, search_results)
                    reply_text = ollama_summary
                else:
                    print("⚠️ No search results found")
                    reply_text = "ไม่พบข้อมูลที่เกี่ยวข้อง"

                # จำกัดความยาวข้อความ (LINE limit: 5000 characters)
                if len(reply_text) > 5000:
                    reply_text = reply_text[:4997] + "..."
                    print(f"✂️ Truncated message to 5000 chars")

                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
                }

                body = {
                    "replyToken": reply_token,
                    "messages": [{"type": "text", "text": reply_text}],
                }

                print(f"📤 Sending reply to LINE API...")
                print(f"📝 Message length: {len(reply_text)} chars")

                # ส่งข้อความกลับไปยัง LINE API
                response = requests.post(
                    "https://api.line.me/v2/bot/message/reply",
                    headers=headers,
                    json=body,
                    timeout=10
                )
                
                print(f"📊 LINE API Response Status: {response.status_code}")
                print(f"📊 LINE API Response: {response.text}")
                
                if response.status_code == 200:
                    print("✅ Message sent successfully!")
                else:
                    print(f"❌ Failed to send message: {response.text}")
                    
        return jsonify({"status": "ok"})
        
    except Exception as e:
        print(f"❌ Error in webhook: {str(e)}")
        import traceback
        print(traceback.format_exc())
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/")
def home():
    return render_template("index.html")


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
