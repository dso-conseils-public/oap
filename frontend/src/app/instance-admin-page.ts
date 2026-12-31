import { HttpErrorResponse } from '@angular/common/http';
import { DatePipe } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { EMPTY, Subject, catchError, forkJoin, of, startWith, switchMap, takeUntil } from 'rxjs';
import { IntegrationCatalogService, IntegrationModel } from './integration-catalog.service';
import { CollectionImportStatus, CollectionStatus, InstanceAdminService, InstanceRow, PackageSettings } from './instance-admin.service';
import { isRecord } from './inventory.service';
import { Layout } from './layout';

@Component({
  selector: 'app-instance-admin-page',
  imports: [DatePipe, FormsModule, Layout, MatButtonModule, RouterLink],
  templateUrl: './instance-admin-page.html',
  styleUrl: './instance-admin-page.scss',
})
export class InstanceAdminPage {
  private readonly api = inject(InstanceAdminService);
  private readonly catalog = inject(IntegrationCatalogService);
  private readonly route = inject(ActivatedRoute);
  private readonly destroyRef = inject(DestroyRef);
  protected readonly reload = new Subject<void>();
  private readonly contextChanged = new Subject<void>();
  private readonly statusChanged = new Subject<void>();
  protected readonly model = signal<IntegrationModel | null>(null);
  protected readonly rows = signal<InstanceRow[]>([]);
  protected readonly loading = signal(true);
  protected readonly saving = signal(false);
  protected readonly error = signal('');
  protected readonly notice = signal('');
  protected readonly editor = signal<'create' | InstanceRow | null>(null);
  protected readonly confirmingDelete = signal<string | null>(null);
  protected readonly openMenu = signal<string | null>(null);
  protected readonly statusRow = signal<InstanceRow | null>(null);
  protected readonly collectionStatus = signal<CollectionStatus | null>(null);
  protected readonly statusLoading = signal(false);
  protected readonly statusError = signal('');
  protected readonly attentionOnly = signal(false);
  protected readonly packageSettings = signal<PackageSettings | null>(null);
  protected readonly defaultsLoading = signal(false);
  protected readonly defaultsFailed = signal(false);
  protected readonly managedFields = signal<string[]>([]);
  protected readonly visibleSecrets = signal<ReadonlySet<string>>(new Set());
  private readonly editorChanged = new Subject<void>();
  protected readonly attentionItems = computed(() => this.collectionStatus()?.imports.filter(item =>
    item.state === 'active' && item.executable && (item.alerts.length > 0 || !item.latest ||
      ['FAILED', 'PARTIAL', 'ABANDONED'].includes(item.latest.status) || this.pendingCount(item.pending) > 0)) ?? []);
  protected readonly visibleImports = computed(() => this.attentionOnly() ? this.attentionItems() : this.collectionStatus()?.imports ?? []);
  protected form: Record<string, string> = {};
  protected settingsValues: Record<string, number> = {};

  constructor() {
    this.route.paramMap.pipe(switchMap(params => {
      this.notice.set('');
      return this.reload.pipe(startWith(undefined), switchMap(() => {
        this.contextChanged.next();
        this.statusChanged.next();
        this.statusRow.set(null);
        this.collectionStatus.set(null);
        this.statusError.set('');
        this.close();
        this.model.set(null);
        this.rows.set([]);
        this.packageSettings.set(null);
        this.error.set('');
        this.loading.set(true);
        this.saving.set(false);
        return this.catalog.list().pipe(switchMap(models => {
          const model = models.find(m => m.id === params.get('modelId') && m.instance_fields != null);
          if (!model) throw new Error('Administration indisponible pour ce modèle.');
          this.model.set(model);
          return forkJoin({
            rows: this.api.list(model),
            settings: model.settings_fields ? this.api.settings(model) : of(null),
          });
        }), catchError((error: unknown) => {
          this.error.set(errorMessage(error));
          this.loading.set(false);
          return EMPTY;
        }));
      }));
    }), takeUntilDestroyed()).subscribe(result => {
      this.rows.set(result.rows);
      this.packageSettings.set(result.settings);
      this.settingsValues = { ...result.settings?.values };
      this.loading.set(false);
    });
  }

  protected open(model: IntegrationModel, row: InstanceRow | 'create') {
    this.close();
    this.notice.set('');
    this.error.set('');
    this.form = { name: row === 'create' ? '' : row.name };
    for (const f of model.instance_fields ?? []) {
      this.form[f.name] = row !== 'create' && f.type !== 'password' ? row.values[f.name] : '';
    }
    this.editor.set(row);
    if (model.instance_defaults) {
      this.defaultsLoading.set(true);
      this.api.defaults(model, row === 'create' ? null : row.account_key)
        .pipe(takeUntil(this.editorChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
          next: defaults => {
            for (const [key, value] of Object.entries(defaults.values)) {
              if (row === 'create' || defaults.managed_fields.includes(key)) this.form[key] = value;
            }
            this.managedFields.set(defaults.managed_fields);
            for (const field of model.instance_fields ?? []) {
              if (field.type === 'password' && defaults.managed_fields.includes(field.name)) {
                this.form[field.name] = '********';
              }
            }
            this.defaultsLoading.set(false);
          },
          error: error => {
            this.defaultsLoading.set(false);
            this.defaultsFailed.set(true);
            this.error.set(errorMessage(error));
          },
        });
    }
  }

  protected secretVisible(name: string): boolean {
    return this.visibleSecrets().has(name);
  }

  protected toggleSecret(name: string): void {
    this.visibleSecrets.update(current => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name); else next.add(name);
      return next;
    });
  }

  protected close() {
    this.editorChanged.next();
    this.defaultsLoading.set(false);
    this.defaultsFailed.set(false);
    this.managedFields.set([]);
    this.visibleSecrets.set(new Set());
    this.editor.set(null);
    this.confirmingDelete.set(null);
    this.openMenu.set(null);
    this.error.set('');
    this.form = {};
  }

  protected toggleMenu(accountKey: string): void {
    this.openMenu.update(current => current === accountKey ? null : accountKey);
  }

  /** Nombre de colonnes du tableau : instance, identifiant, champs non secrets, actions. */
  protected columnCount(model: IntegrationModel): number {
    return 3 + (model.instance_fields?.filter(field => field.type !== 'password').length ?? 0);
  }

  protected duplicate(): boolean {
    const edit = this.editor();
    const name = this.form['name']?.trim().toLowerCase();
    return !!name && this.rows().some(r => r.name.trim().toLowerCase() === name &&
      (edit === 'create' || r.account_key !== edit?.account_key));
  }

  protected incomplete(model: IntegrationModel): boolean {
    return this.defaultsLoading() || this.defaultsFailed() || !this.form['name']?.trim() || !!model.instance_fields?.some(f =>
      !(f.type === 'password' ? this.form[f.name] : this.form[f.name]?.trim()));
  }

  protected submit(model: IntegrationModel, testOnly: boolean) {
    const edit = this.editor();
    if (this.saving() || !edit) return;
    this.error.set('');
    this.notice.set('');
    if (this.incomplete(model)) {
      this.error.set('Renseignez tous les champs obligatoires.');
      return;
    }
    if (!testOnly && this.duplicate()) { this.error.set('Ce nom d’instance est déjà utilisé.'); return; }
    this.saving.set(true);
    const form = Object.fromEntries(Object.entries(this.form).filter(([key]) => !this.managedFields().includes(key)));
    if (testOnly) {
      this.api.test(model, form).pipe(takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
        next: key => { this.saving.set(false); this.notice.set(`Connexion vérifiée : ${key}. Aucune modification enregistrée.`); },
        error: error => this.failed(error),
      });
    } else {
      this.api.save(model, form, edit === 'create' ? null : edit.account_key)
        .pipe(takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
          next: () => {
            this.notice.set('Connexion vérifiée. Instance enregistrée.');
            this.reload.next();
          },
          error: error => this.failed(error),
        });
    }
  }

  protected testSaved(model: IntegrationModel, row: InstanceRow) {
    if (this.saving()) return;
    this.saving.set(true);
    this.error.set('');
    this.notice.set('');
    this.api.testSaved(model, row.account_key)
      .pipe(takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
        next: () => { this.saving.set(false); this.notice.set(`Connexion vérifiée : ${row.name}.`); },
        error: error => this.failed(error),
      });
  }

  protected saveSettings(model: IntegrationModel) {
    const saved = this.packageSettings();
    if (!saved || this.saving()) return;
    if (model.settings_fields?.some(field => {
      const value = this.settingsValues[field.name];
      return !Number.isSafeInteger(value) || value < field.minimum || value > field.maximum;
    })) {
      this.error.set('Vérifiez les limites des paramètres du package.');
      return;
    }
    this.saving.set(true);
    this.error.set('');
    this.notice.set('');
    this.api.saveSettings(model, { revision: saved.revision, values: { ...this.settingsValues } })
      .pipe(takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
        next: () => { this.notice.set('Configuration du package enregistrée.'); this.reload.next(); },
        error: error => this.failed(error),
      });
  }

  protected remove(model: IntegrationModel, row: InstanceRow, purge: boolean) {
    if (this.saving() || this.confirmingDelete() !== row.account_key) return;
    this.saving.set(true);
    this.error.set('');
    this.notice.set('');
    this.api.delete(model, row.account_key, purge).pipe(takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
      next: () => {
        this.notice.set(purge
          ? 'Instance supprimée ; données collectées supprimées.'
          : 'Instance supprimée. Données conservées.');
        this.reload.next();
      },
      error: error => this.failed(error),
    });
  }

  protected showCollection(model: IntegrationModel, row: InstanceRow) {
    if (this.statusRow()?.account_key === row.account_key) {
      this.statusChanged.next();
      this.statusRow.set(null);
      this.collectionStatus.set(null);
      this.statusLoading.set(false);
      return;
    }
    this.attentionOnly.set(false);
    this.refreshCollection(model, row);
  }

  protected refreshCollection(model: IntegrationModel, row: InstanceRow) {
    this.statusChanged.next();
    this.statusRow.set(row);
    this.collectionStatus.set(null);
    this.statusError.set('');
    this.statusLoading.set(true);
    this.api.collection(model, row.account_key)
      .pipe(takeUntil(this.statusChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
        next: status => { this.collectionStatus.set(status); this.statusLoading.set(false); },
        error: error => { this.statusError.set(errorMessage(error)); this.statusLoading.set(false); },
      });
  }

  protected runLabel(item: CollectionImportStatus): string {
    if (item.state === 'suspended') return 'Suspendu';
    if (!item.executable) return 'Non configurée';
    if (!item.latest) return 'Sans passage vérifié';
    return { SUCCESS: 'Réussi', RUNNING: 'En cours', FAILED: 'Échec', PARTIAL: 'Partiel',
      ABANDONED: 'Interrompu' }[item.latest.status];
  }

  protected pendingCount(counts: Record<string, number>): number {
    return Object.values(counts).reduce((total, count) => total + count, 0);
  }

  protected seconds(milliseconds: number): string {
    return milliseconds < 1000 ? `${milliseconds} ms` : `${(milliseconds / 1000).toFixed(1)} s`;
  }

  private failed(error: unknown) { this.error.set(errorMessage(error)); this.saving.set(false); }
}

function errorMessage(error: unknown): string {
  if (error instanceof HttpErrorResponse) {
    const detail: unknown = isRecord(error.error) ? error.error['detail'] : null;
    if (typeof detail === 'string') return detail;
    if (isRecord(detail) && typeof detail['error'] === 'string') return detail['error'];
    return `La requête a échoué (HTTP ${error.status}).`;
  }
  return error instanceof Error ? error.message : 'Une erreur inattendue est survenue.';
}
