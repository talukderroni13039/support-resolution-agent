import { Routes } from '@angular/router';

import { ChatComponent } from './chat/chat.component';
import { StaffComponent } from './staff/staff.component';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'chat' },
  { path: 'chat', component: ChatComponent, title: 'Chat · StepUp Shoes Support' },
  { path: 'staff', component: StaffComponent, title: 'Staff · StepUp Shoes Support' },
  { path: '**', redirectTo: 'chat' },
];
