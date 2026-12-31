import { Component, OnInit, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import {
  ImportDefinition, ImportMethod, isImportDetail, isImportParent, isImportVariants, isUpdatePolicy,
} from './integration-imports.service';

export function emptyImportDefinition(): ImportDefinition {
  return { name: '', method: 'GET', path: '', schedule: '*/5 * * * *', items_path: '', id_field: '',
    object_type: '', custom_object_type: false, version_field: '', pagination: 'none',
    count_parameter: true, require_total: false, verify_first_page: false,
    variants: [], pre_process: [], post_process: [] };
}

@Component({
  selector: 'app-import-editor',
  imports: [FormsModule, MatButtonModule],
  templateUrl: './import-editor.html',
  styleUrl: './instance-admin-page.scss',
})
export class ImportEditor implements OnInit {
  readonly heading = input.required<string>();
  readonly definition = input.required<ImportDefinition>();
  readonly saving = input(false);
  readonly serverError = input('');
  readonly saved = output<ImportDefinition>();
  readonly cancelled = output<void>();
  protected readonly error = signal('');
  /** Définition validée en attente de confirmation avant l'émission de `saved`. */
  protected readonly pending = signal<ImportDefinition | null>(null);
  protected readonly methods: ImportMethod[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];
  protected form: ImportDefinition = emptyImportDefinition();
  protected variantsJson = '[]';
  protected preProcessorsText = '';
  protected processorsText = '';
  protected detailJson = 'null';
  protected parentJson = 'null';
  protected updateJson = 'null';

  ngOnInit(): void {
    this.form = { ...this.definition() };
    this.variantsJson = JSON.stringify(this.form.variants, null, 2);
    this.preProcessorsText = this.form.pre_process.join(', ');
    this.processorsText = this.form.post_process.join(', ');
    this.detailJson = JSON.stringify(this.form.detail ?? null, null, 2);
    this.parentJson = JSON.stringify(this.form.parent ?? null, null, 2);
    this.updateJson = JSON.stringify(this.form.update ?? null, null, 2);
  }

  protected submit(): void {
    let variants: unknown;
    let detail: unknown;
    let parent: unknown;
    let update: unknown;
    try {
      variants = JSON.parse(this.variantsJson);
      detail = JSON.parse(this.detailJson);
      parent = JSON.parse(this.parentJson);
      update = JSON.parse(this.updateJson);
    } catch {
      this.error.set('Les variantes, le détail, le parent et la mise à jour doivent être du JSON valide.');
      return;
    }
    if (!isImportDetail(detail) || !isImportParent(parent)) {
      this.error.set('Configuration du détail ou du parent invalide.');
      return;
    }
    if (!isImportVariants(variants)) {
      this.error.set('Chaque variante doit contenir name, query et deleted.');
      return;
    }
    if (!isUpdatePolicy(update)) {
      this.error.set('Configuration de mise à jour invalide : vérifiez la stratégie (time_windows ou ordered), les dates, les limites et la qualification.');
      return;
    }
    this.error.set('');
    this.pending.set({ ...this.form, name: this.form.name.trim(), path: this.form.path.trim(),
      schedule: this.form.schedule.trim(), items_path: this.form.items_path.trim(), id_field: this.form.id_field.trim(),
      object_type: this.form.object_type.trim(), version_field: this.form.version_field.trim(), variants, detail, parent, update,
      pre_process: this.preProcessorsText.split(',').map(name => name.trim()).filter(Boolean),
      post_process: this.processorsText.split(',').map(name => name.trim()).filter(Boolean) });
  }

  protected confirmSave(): void {
    const value = this.pending();
    if (!value) return;
    this.pending.set(null);
    this.saved.emit(value);
  }

  protected backToForm(): void {
    this.pending.set(null);
  }
}
