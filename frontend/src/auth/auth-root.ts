import { Component } from '@angular/core';
import { RouterOutlet, Routes } from '@angular/router';

@Component({
  selector: 'app-auth-root',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
export class AuthRoot {}

export const authRoutes: Routes = [
  { path: 'login', title: 'OAP - Connexion', loadComponent: () => import('./login-page').then(page => page.LoginPage) },
  { path: '**', redirectTo: 'login' },
];
