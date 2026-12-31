import { HttpClient } from '@angular/common/http';
import { computed, inject, Injectable, signal } from '@angular/core';

export interface WhoAmI {
  role: 'admin' | 'anonymous';
  username: string | null;
  admin_enabled: boolean;
}

@Injectable({ providedIn: 'root' })
export class SessionService {
  private readonly http = inject(HttpClient);
  readonly role = signal<'admin' | 'anonymous'>('anonymous');
  readonly username = signal<string | null>(null);
  readonly adminEnabled = signal(false);
  readonly isAdmin = computed(() => this.role() === 'admin');
  private requested = false;
  private resolveReady!: () => void;
  readonly ready: Promise<void> = new Promise(resolve => {
    this.resolveReady = resolve;
  });

  ensureLoaded(): void {
    if (this.requested) return;
    this.requested = true;
    this.http.get<WhoAmI>('/whoami').subscribe({
      next: who => {
        this.role.set(who.role);
        this.username.set(who.username);
        this.adminEnabled.set(who.admin_enabled);
        this.resolveReady();
      },
      error: () => this.resolveReady(),
    });
  }
}
