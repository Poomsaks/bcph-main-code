import { ComponentFixture, TestBed } from '@angular/core/testing';

import { LlmbcphComponent } from './llm-bcph.component';

describe('LlmbcphComponent', () => {
  let component: LlmbcphComponent;
  let fixture: ComponentFixture<LlmbcphComponent>;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      declarations: [LlmbcphComponent]
    })
    .compileComponents();

    fixture = TestBed.createComponent(LlmbcphComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });
});
