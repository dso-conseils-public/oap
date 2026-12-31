import { TestBed } from '@angular/core/testing';
import { ImportEditor, emptyImportDefinition } from './import-editor';
import { ImportDefinition } from './integration-imports.service';

describe('ImportEditor', () => {
  type Update = NonNullable<ImportDefinition['update']>;
  const existing: ImportDefinition = {
    name: 'Déploiements', method: 'GET', path: '/deployments', schedule: '*/5 * * * *',
    items_path: 'content', id_field: 'id', object_type: 'deployment', version_field: 'lastUpdatedAt',
    pagination: 'page_size', variants: [{ name: 'deleted', query: { deleted: 'true' }, deleted: true }],
    pre_process: [], post_process: ['vra_mark_deleted_resources'],
  };
  const timeWindows: Update = {
    strategy: 'time_windows', qualification: 'mock_only',
    created: { source_field: 'createdAt', query_parameter: 'createdAt' },
    modified: { source_field: 'lastUpdatedAt', query_parameter: 'lastUpdatedAt' },
    max_window_seconds: 3600, overlap_seconds: 60, settle_seconds: 10,
    max_gap_seconds: 604800, max_requests: 500, max_run_seconds: 120,
    max_objects: 50000, dependents: ['resource', 'request'],
  };
  const ordered: Update = {
    strategy: 'ordered', qualification: 'source_verified', date: { source_field: 'createdAt', query_parameter: 'sort' },
    max_window_seconds: 3600, overlap_seconds: 60, settle_seconds: 10,
    max_gap_seconds: 604800, max_requests: 500, max_run_seconds: 120,
    max_objects: 50000, dependents: ['resource', 'request'],
  };
  const requests: ImportDefinition = {
    ...existing, path: '/deployments/{parent_id}/requests', detail: null,
    parent: {
      path: '/deployments', pagination: 'page_size', field: 'deploymentId',
      items_path: 'content', id_field: 'id', variants: [], pre_process: [],
    },
  };

  async function open(definition: ImportDefinition) {
    const fixture = TestBed.createComponent(ImportEditor);
    fixture.componentRef.setInput('heading', 'Modifier');
    fixture.componentRef.setInput('definition', definition);
    const saved: ImportDefinition[] = [];
    fixture.componentInstance.saved.subscribe(value => saved.push(value));
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const submit = (autoConfirm = true) => {
      root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      fixture.detectChanges();
      if (autoConfirm) confirm();
    };
    const confirm = () => {
      const button = Array.from(root.querySelectorAll<HTMLButtonElement>('.recap .form-actions button'))
        .find(item => item.textContent?.includes('Confirmer'));
      button?.click();
      fixture.detectChanges();
    };
    const type = (selector: string, value: string) => {
      const input = root.querySelector<HTMLInputElement | HTMLTextAreaElement>(selector)!;
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      fixture.detectChanges();
    };
    return { fixture, root, saved, submit, type };
  }

  const untouched: [string, ImportDefinition][] = [
    ['the detail and the pagination options', {
      ...existing, path: '/vco/api/workflows', pagination: 'start_index', count_parameter: false,
      require_total: false, verify_first_page: true,
      detail: { path: '/vco/api/workflows/{id}/content', id_field: 'id' }, parent: null,
    }],
    ['the parent source', requests],
    ['a time_windows update', { ...existing, update: timeWindows }],
    ['an ordered update and the parent delta', { ...requests, parent_delta: true, update: ordered }],
    ['the custom object type', {
      ...existing, name: 'Custom', path: '/custom', id_field: 'key', object_type: 'custom_kind',
      custom_object_type: true, version_field: '', variants: [], post_process: [],
    }],
  ];
  for (const [label, definition] of untouched) {
    it(`keeps ${label} when the definition is submitted untouched`, async () => {
      const { saved, submit } = await open(definition);
      submit();
      expect(saved).toHaveLength(1);
      expect(saved[0]).toMatchObject(definition);
    });
  }

  it('shows a recap and emits saved only after confirmation', async () => {
    const { fixture, root, saved, submit } = await open(existing);
    submit(false);
    expect(saved).toEqual([]);
    const recap = root.querySelector('.recap');
    expect(recap?.textContent).toContain(existing.name);
    expect(recap?.textContent).toContain(existing.path);
    const back = Array.from(root.querySelectorAll<HTMLButtonElement>('.recap .form-actions button'))
      .find(item => item.textContent?.includes('Revenir'))!;
    back.click();
    fixture.detectChanges();
    expect(root.querySelector('.recap')).toBeNull();
    expect(root.querySelector('form')).not.toBeNull();
    submit();
    expect(saved).toHaveLength(1);
    expect(saved[0]).toMatchObject(existing);
  });

  it('sends the edited name and keeps the other settings', async () => {
    const { saved, submit, type } = await open({ ...existing, update: timeWindows });
    type('input[name="name"]', '  Nouveau nom ');
    submit();
    expect(saved[0]).toMatchObject({ ...existing, update: timeWindows, name: 'Nouveau nom' });
  });

  it('sends the JSON blocks as they were edited', async () => {
    const { saved, submit, type } = await open(requests);
    const detail = { path: '/deployments/{id}', id_field: 'id' };
    const parent = { ...requests.parent!, field: 'projectId' };
    type('[name="detail"]', JSON.stringify(detail));
    type('[name="parent"]', JSON.stringify(parent));
    type('[name="variants"]', '[]');
    type('[name="update"]', JSON.stringify(ordered));
    submit();
    expect(saved[0]).toMatchObject({ detail, parent, variants: [], update: ordered });
  });

  it('rejects an unsupported update strategy instead of dropping it', async () => {
    const { root, saved, submit, type } = await open({ ...existing, update: timeWindows });
    type('[name="update"]', JSON.stringify({ ...timeWindows, qualification: 'production' }));
    submit();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('mise à jour invalide');
    expect(saved).toEqual([]);
  });

  it('builds a manually defined import with the default method and schedule', async () => {
    const { saved, submit, type } = await open(emptyImportDefinition());
    type('input[name="name"]', 'Projets');
    type('input[name="path"]', '/iaas/api/projects');
    submit();
    expect(saved[0]).toMatchObject({ name: 'Projets', method: 'GET', path: '/iaas/api/projects', schedule: '*/5 * * * *' });
  });

  it('shows the refusal of the server and locks the form while saving', async () => {
    const { fixture, root } = await open(existing);
    fixture.componentRef.setInput('serverError', 'Le contrat de collecte ne peut pas être changé.');
    fixture.componentRef.setInput('saving', true);
    fixture.detectChanges();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('Le contrat de collecte ne peut pas être changé.');
    const [save, cancel] = Array.from(root.querySelectorAll<HTMLButtonElement>('.form-actions button'));
    expect(save.disabled).toBe(true);
    expect(save.textContent?.trim()).toBe('Enregistrement…');
    expect(cancel.disabled).toBe(true);
  });
});
