import { Component, inject, signal } from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute } from '@angular/router';

@Component({
  selector: 'app-login-page',
  imports: [MatButtonModule],
  templateUrl: './login-page.html',
  styleUrl: './auth-page.scss',
})
export class LoginPage {
  private readonly route = inject(ActivatedRoute);
  protected readonly nextUrl = this.route.snapshot.queryParamMap.get('nextUrl') || '/app/';
  protected readonly error = this.route.snapshot.queryParamMap.get('error') === 'true';
  protected readonly serverError = this.route.snapshot.queryParamMap.get('serverError') === 'true';
  protected readonly showPassword = signal(false);
}
