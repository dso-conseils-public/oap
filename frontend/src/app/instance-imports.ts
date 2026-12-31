import { NgTemplateOutlet } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute } from '@angular/router';
import { Subject, takeUntil } from 'rxjs';
import { ImportEditor, emptyImportDefinition } from './import-editor';
import { ImportDefinition, IntegrationImportsService, OpenApiOperation } from './integration-imports.service';
import { ImportInstance, InstanceImport, InstanceImportState, InstanceImportsService } from './instance-imports.service';
import { MenuSummaryService } from './menu-summary.service';

interface EditorState {
  item: InstanceImport | null;
  definition: ImportDefinition;
}

@Component({
  selector: 'app-instance-imports',
  imports: [FormsModule, MatButtonModule, ImportEditor, NgTemplateOutlet],
  templateUrl: './instance-imports.html',
  styleUrl: './instance-admin-page.scss',
})
export class InstanceImports {
  private readonly service = inject(InstanceImportsService);
  private readonly menuSummary = inject(MenuSummaryService);
  private readonly openApi = inject(IntegrationImportsService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly modelChanged = new Subject<void>();
  private readonly instanceChanged = new Subject<void>();
  private modelId = '';
  protected readonly instances = signal<ImportInstance[]>([]);
  protected readonly instanceId = signal('');
  protected readonly imports = signal<InstanceImport[]>([]);
  protected readonly loadingInstances = signal(true);
  protected readonly loadingImports = signal(false);
  protected readonly importsLoaded = signal(false);
  protected readonly changingId = signal<number | null>(null);
  protected readonly editor = signal<EditorState | null>(null);
  protected readonly saving = signal(false);
  protected readonly editorError = signal('');
  protected readonly confirmingId = signal<number | null>(null);
  protected readonly operations = signal<OpenApiOperation[]>([]);
  protected readonly busy = computed(() =>
    this.changingId() !== null || this.editor() !== null || this.confirmingId() !== null);
  /** Imports du manifeste du package (swagger) vs ajouts manuels, pour un menu dépliable par source. */
  protected readonly manifestImports = computed(() => this.imports().filter(item => item.manifest_ref !== null));
  protected readonly manualImports = computed(() => this.imports().filter(item => item.manifest_ref === null));
  protected readonly error = signal('');
  protected readonly notice = signal('');

  constructor() {
    inject(ActivatedRoute).paramMap.pipe(takeUntilDestroyed()).subscribe(params => {
      this.modelChanged.next();
      this.modelId = params.get('modelId') ?? '';
      this.instances.set([]);
      this.operations.set([]);
      this.select('');
      this.loadInstances();
    });
  }

  protected loadInstances(): void {
    this.loadingInstances.set(true);
    this.error.set('');
    this.service.instances(this.modelId).pipe(takeUntil(this.modelChanged), takeUntilDestroyed(this.destroyRef)).subscribe({
      next: instances => {
        this.instances.set(instances);
        this.loadingInstances.set(false);
        if (instances.length === 1) this.select(instances[0].account_key);
      },
      error: error => {
        this.error.set(`Impossible de charger les instances. ${this.errorMessage(error)}`);
        this.loadingInstances.set(false);
      },
    });
  }

  protected select(instanceId: string): void {
    this.instanceChanged.next();
    this.instanceId.set(instanceId);
    this.imports.set([]);
    this.importsLoaded.set(false);
    this.loadingImports.set(false);
    this.changingId.set(null);
    this.confirmingId.set(null);
    this.editor.set(null);
    this.saving.set(false);
    this.editorError.set('');
    this.error.set('');
    this.notice.set('');
    if (instanceId) this.loadImports();
  }

  protected loadImports(): void {
    const instanceId = this.instanceId();
    this.loadingImports.set(true);
    this.error.set('');
    this.service.list(this.modelId, instanceId).pipe(
      takeUntil(this.modelChanged), takeUntil(this.instanceChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: imports => {
        this.imports.set(imports);
        this.importsLoaded.set(true);
        this.loadingImports.set(false);
      },
      error: error => {
        this.error.set(`Impossible de charger les imports de l’instance. ${this.errorMessage(error)}`);
        this.loadingImports.set(false);
      },
    });
  }

  protected toggleState(item: InstanceImport): void {
    const suspend = item.state === 'active';
    const name = item.definition.name;
    this.changingId.set(item.id);
    this.error.set('');
    this.notice.set('');
    this.service.setState(this.modelId, this.instanceId(), item, suspend ? 'suspended' : 'active').pipe(
      takeUntil(this.modelChanged), takeUntil(this.instanceChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: changed => {
        this.imports.set(this.imports().map(existing => existing.id === changed.id ? changed : existing));
        this.changingId.set(null);
        this.notice.set(suspend ? `Import « ${name} » suspendu : il n’est plus collecté.` : `Import « ${name} » réactivé.`);
      },
      error: error => {
        this.changingId.set(null);
        if (this.isConflict(error)) {
          this.reloadAfterConflict(name);
          return;
        }
        this.error.set(`Impossible de ${suspend ? 'suspendre' : 'réactiver'} l’import « ${name} ». ${this.errorMessage(error)}`);
      },
    });
  }

  protected edit(item: InstanceImport): void {
    this.openEditor(item, item.definition);
  }

  protected add(): void {
    this.openEditor(null, emptyImportDefinition());
  }

  protected addOperation(operation: OpenApiOperation): void {
    this.openEditor(null, { ...emptyImportDefinition(), ...operation });
  }

  protected cancelEdit(): void {
    this.editor.set(null);
    this.editorError.set('');
  }

  protected save(definition: ImportDefinition): void {
    const state = this.editor();
    if (state === null) return;
    const item = state.item;
    const name = item?.definition.name ?? definition.name;
    this.saving.set(true);
    this.editorError.set('');
    const request = item === null
      ? this.service.add(this.modelId, this.instanceId(), definition)
      : this.service.replace(this.modelId, this.instanceId(), item, definition);
    request.pipe(
      takeUntil(this.modelChanged), takeUntil(this.instanceChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: saved => {
        this.imports.set(item === null
          ? [...this.imports(), saved]
          : this.imports().map(existing => existing.id === saved.id ? saved : existing));
        this.saving.set(false);
        this.editor.set(null);
        this.notice.set(item === null
          ? `Import « ${saved.definition.name} » ajouté à la liste de l’instance (actif).`
          : `Import « ${saved.definition.name} » modifié.`);
      },
      error: error => {
        this.saving.set(false);
        if (item !== null && this.isConflict(error)) {
          this.editor.set(null);
          this.reloadAfterConflict(name);
          return;
        }
        this.editorError.set(`Impossible d’${item === null ? 'ajouter' : 'enregistrer'} l’import « ${name} ». ${this.errorMessage(error)}`);
      },
    });
  }

  protected askRemove(item: InstanceImport): void {
    this.error.set('');
    this.notice.set('');
    this.confirmingId.set(item.id);
  }

  protected cancelRemove(): void {
    this.confirmingId.set(null);
  }

  protected remove(item: InstanceImport, purge: boolean): void {
    const name = item.definition.name;
    this.changingId.set(item.id);
    this.service.remove(this.modelId, this.instanceId(), item, purge).pipe(
      takeUntil(this.modelChanged), takeUntil(this.instanceChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: () => {
        this.imports.set(this.imports().filter(existing => existing.id !== item.id));
        this.changingId.set(null);
        this.confirmingId.set(null);
        this.menuSummary.refresh(this.modelId);
        this.notice.set(purge
          ? `Import « ${name} » retiré ; données collectées supprimées.`
          : `Import « ${name} » retiré de la liste de l’instance. Données conservées.`);
      },
      error: error => {
        this.changingId.set(null);
        this.confirmingId.set(null);
        if (this.isConflict(error)) {
          this.reloadAfterConflict(name);
          return;
        }
        this.error.set(`Impossible de retirer l’import « ${name} ». ${this.errorMessage(error)}`);
      },
    });
  }

  protected readFile(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    this.error.set('');
    this.notice.set('');
    this.operations.set([]);
    if (file.size > 2 * 1024 * 1024) {
      this.error.set('Le fichier OpenAPI dépasse 2 Mo.');
      return;
    }
    this.openApi.inspectOpenApi(this.modelId, file).pipe(
      takeUntil(this.modelChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: operations => {
        this.operations.set(operations);
        if (operations.length === 0) this.notice.set('Aucune opération compatible trouvée dans le fichier.');
      },
      error: error => this.error.set(this.errorMessage(error)),
    });
  }

  protected isListed(operation: OpenApiOperation): boolean {
    return this.imports().some(existing => existing.definition.method === operation.method
      && existing.definition.path === operation.path);
  }

  protected stateLabel(state: InstanceImportState): string {
    return state === 'active' ? 'Actif' : 'Suspendu';
  }

  private openEditor(item: InstanceImport | null, definition: ImportDefinition): void {
    this.error.set('');
    this.notice.set('');
    this.editorError.set('');
    this.editor.set({ item, definition });
  }

  private isConflict(error: unknown): boolean {
    return error instanceof HttpErrorResponse && error.status === 409;
  }

  private reloadAfterConflict(name: string): void {
    this.loadImports();
    this.error.set(`L’import « ${name} » a été modifié ailleurs : la liste a été rechargée, recommencez.`);
  }

  private errorMessage(error: unknown): string {
    if (error instanceof HttpErrorResponse) {
      if (typeof error.error?.detail === 'string') return error.error.detail;
      if (error.status === 422) return 'Configuration invalide : vérifiez les champs et la fréquence cron.';
      return error.status ? `La requête a échoué (HTTP ${error.status}).` : 'Serveur OAP injoignable.';
    }
    if (error instanceof Error) return error.message;
    return 'Une erreur empêche la lecture des imports.';
  }
}
