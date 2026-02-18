import { NgModule } from '@angular/core';
import { RouterModule, Routes } from '@angular/router';
import { LlmbcphComponent } from './llm-bcph/llm-bcph.component';
import { MainComponent } from './main/main.component';

const routes: Routes = [
  { path: '', component: MainComponent },
  { path: 'llm-bcph', component: LlmbcphComponent },
];

@NgModule({
  imports: [RouterModule.forRoot(routes)],
  exports: [RouterModule]
})
export class AppRoutingModule { }
