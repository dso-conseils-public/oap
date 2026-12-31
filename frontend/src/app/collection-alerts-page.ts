import { HttpErrorResponse } from '@angular/common/http';
import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { RouterLink } from '@angular/router';
import { CollectionAlertConfig, CollectionAlertsService } from './collection-alerts.service';
import { Layout } from './layout';

@Component({
  selector: 'app-collection-alerts-page',
  imports: [FormsModule, Layout, MatButtonModule, RouterLink],
  templateUrl: './collection-alerts-page.html',
  styleUrl: './instance-admin-page.scss',
})
export class CollectionAlertsPage {
  private readonly service = inject(CollectionAlertsService);
  protected form: CollectionAlertConfig | null = null;
  protected readonly loading = signal(true);
  protected readonly saving = signal(false);
  protected readonly error = signal('');
  protected readonly notice = signal('');

  constructor() { this.load(); }

  protected load(): void {
    this.form = null;
    this.loading.set(true);
    this.error.set('');
    this.service.get().subscribe({
      next: config => { this.form = config; this.loading.set(false); },
      error: () => { this.error.set('Impossible de charger la configuration des alertes.'); this.loading.set(false); },
    });
  }

  protected save(): void {
    if (!this.form || this.saving()) return;
    if (!Number.isInteger(this.form.missed_occurrences) ||
        this.form.missed_occurrences < 1 || this.form.missed_occurrences > 100) {
      this.error.set('Le nombre d’échéances doit être compris entre 1 et 100.');
      return;
    }
    this.error.set('');
    this.notice.set('');
    this.saving.set(true);
    this.service.save(this.form).subscribe({
      next: config => {
        this.form = config;
        this.saving.set(false);
        this.notice.set('Configuration globale enregistrée.');
      },
      error: error => {
        this.saving.set(false);
        this.error.set(error instanceof HttpErrorResponse && error.status === 409
          ? 'La configuration a changé ailleurs. Rechargez-la avant de réessayer.'
          : 'Impossible d’enregistrer la configuration des alertes.');
      },
    });
  }
}
