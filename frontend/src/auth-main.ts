import { provideHttpClient } from '@angular/common/http';
import { bootstrapApplication } from '@angular/platform-browser';
import { provideRouter } from '@angular/router';
import { AuthRoot, authRoutes } from './auth/auth-root';

bootstrapApplication(AuthRoot, { providers: [provideHttpClient(), provideRouter(authRoutes)] })
  .catch(error => console.error(error));
