import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap } from '@angular/router';
import { of } from 'rxjs';
import { InstanceImports } from './instance-imports';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('InstanceImports', () => {
  const instancesUrl = '/cred/integrations/vra';
  const importsUrl = (instance: string) => `/integrations/models/vra/instances/${instance}/imports`;
  const row = (id: number, name: string, state: 'active' | 'suspended') => ({
    id, position: id - 1, manifest_ref: name, state, revision: 1,
    definition: {
      name, method: 'GET', path: `/api/${id}`, schedule: '*/5 * * * *', items_path: 'content', id_field: 'id',
      object_type: '', pagination: 'page_size', variants: [], pre_process: [], post_process: [],
    },
  });

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [InstanceImports],
      providers: [
        provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: ActivatedRoute, useValue: { paramMap: of(convertToParamMap({ modelId: 'vra' })) } },
      ],
    });
  });

  it('lists the imports of the only instance with their state', () => {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'prod', name: 'Production', host: 'vra.example' }]);
    http.expectOne(importsUrl('prod')).flush([row(1, 'Déploiements', 'active'), row(2, 'Projets', 'suspended')]);
    fixture.detectChanges();
    const lines = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('tbody tr'))
      .map(line => Array.from(line.querySelectorAll('td')).map(cell => cell.classList.contains('actions')
        ? Array.from(cell.querySelectorAll('button')).map(button => button.textContent?.trim())
        : cell.textContent?.trim()));
    expect(lines).toEqual([
      ['Déploiements', 'GET', '/api/1', '*/5 * * * *', 'Actif', ['Suspendre', 'Modifier']],
      ['Projets', 'GET', '/api/2', '*/5 * * * *', 'Suspendu', ['Réactiver', 'Modifier']],
    ]);
    http.verify();
  });

  it('waits for a choice among several instances and drops the previous answer when the choice changes', async () => {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'a', name: 'VCFA 9.0' }, { account_key: 'b', name: 'VCFA 9.1' }]);
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.textContent).toContain('Choisissez une instance');
    http.expectNone(importsUrl('a'));
    const select = root.querySelector<HTMLSelectElement>('select')!;
    const choose = (value: string) => {
      select.value = value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    };
    choose('a');
    const slow = http.expectOne(importsUrl('a'));
    choose('b');
    expect(slow.cancelled).toBe(true);
    http.expectOne(importsUrl('b')).flush([row(1, 'Tags', 'suspended')]);
    fixture.detectChanges();
    expect(root.querySelector('tbody')?.textContent).toContain('Tags');
    expect(root.querySelector('tbody')?.textContent).toContain('Suspendu');
    http.verify();
  });

  it('shows the failure instead of an empty list when the imports cannot be read', () => {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'prod', name: 'Production' }]);
    http.expectOne(importsUrl('prod')).flush({ detail: 'Instance inconnue.' }, { status: 404, statusText: 'Not Found' });
    fixture.detectChanges();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('Impossible de charger les imports');
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('Instance inconnue.');
    expect(root.querySelector('table')).toBeNull();
    http.verify();
  });

  it('rejects an import whose state is unknown', () => {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'prod', name: 'Production' }]);
    http.expectOne(importsUrl('prod')).flush([{ ...row(1, 'Projets', 'active'), state: 'excluded' }]);
    fixture.detectChanges();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('Réponse des imports de l’instance invalide.');
    expect(root.querySelector('table')).toBeNull();
    http.verify();
  });

  function open(rows: unknown[]) {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'prod', name: 'Production' }]);
    http.expectOne(importsUrl('prod')).flush(rows);
    fixture.detectChanges();
    return { fixture, http, root: fixture.nativeElement as HTMLElement };
  }
  const buttons = (root: HTMLElement) => Array.from(root.querySelectorAll<HTMLButtonElement>('tbody button'));

  it('suspends then reactivates an import with the revision returned by the previous change', () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    buttons(root)[0].click();
    const suspend = http.expectOne(`${importsUrl('prod')}/1/state`);
    expect(suspend.request.method).toBe('PUT');
    expect(suspend.request.body).toEqual({ state: 'suspended', revision: 1 });
    fixture.detectChanges();
    expect(buttons(root)[0].disabled).toBe(true);
    suspend.flush({ ...row(1, 'Déploiements', 'suspended'), revision: 2 });
    fixture.detectChanges();
    expect(root.querySelector('tbody')?.textContent).toContain('Suspendu');
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Import « Déploiements » suspendu');
    expect(buttons(root)[0].textContent?.trim()).toBe('Réactiver');
    expect(buttons(root)[0].disabled).toBe(false);
    buttons(root)[0].click();
    const reactivate = http.expectOne(`${importsUrl('prod')}/1/state`);
    expect(reactivate.request.body).toEqual({ state: 'active', revision: 2 });
    reactivate.flush({ ...row(1, 'Déploiements', 'active'), revision: 3 });
    fixture.detectChanges();
    expect(root.querySelector('tbody')?.textContent).toContain('Actif');
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Import « Déploiements » réactivé.');
    http.verify();
  });

  it('reloads the list when another session already changed the import', () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    buttons(root)[0].click();
    http.expectOne(`${importsUrl('prod')}/1/state`)
      .flush({ detail: 'Import modifié ailleurs : rechargez la liste.' }, { status: 409, statusText: 'Conflict' });
    http.expectOne(importsUrl('prod')).flush([{ ...row(1, 'Déploiements', 'suspended'), revision: 4 }]);
    fixture.detectChanges();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('a été modifié ailleurs : la liste a été rechargée');
    expect(root.querySelector('tbody')?.textContent).toContain('Suspendu');
    expect(buttons(root)[0].disabled).toBe(false);
    http.verify();
  });

  it('keeps the state and shows the server answer when the change fails', () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    buttons(root)[0].click();
    http.expectOne(`${importsUrl('prod')}/1/state`)
      .flush({ detail: 'Import introuvable.' }, { status: 404, statusText: 'Not Found' });
    fixture.detectChanges();
    expect(root.querySelector('[role="alert"]')?.textContent)
      .toContain('Impossible de suspendre l’import « Déploiements ». Import introuvable.');
    expect(root.querySelector('tbody')?.textContent).toContain('Actif');
    expect(buttons(root)[0].disabled).toBe(false);
    http.verify();
  });

  it('drops a pending change when another instance is chosen', async () => {
    const fixture = TestBed.createComponent(InstanceImports);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(instancesUrl).flush([{ account_key: 'a', name: 'VCFA 9.0' }, { account_key: 'b', name: 'VCFA 9.1' }]);
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const select = root.querySelector<HTMLSelectElement>('select')!;
    const choose = (value: string) => {
      select.value = value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    };
    choose('a');
    http.expectOne(importsUrl('a')).flush([row(1, 'Tags', 'active')]);
    fixture.detectChanges();
    buttons(root)[0].click();
    const change = http.expectOne(`${importsUrl('a')}/1/state`);
    choose('b');
    expect(change.cancelled).toBe(true);
    http.expectOne(importsUrl('b')).flush([row(2, 'Projets', 'active')]);
    fixture.detectChanges();
    expect(root.querySelector('tbody')?.textContent).toContain('Projets');
    expect(root.querySelector('[role="status"]')).toBeNull();
    expect(buttons(root)[0].disabled).toBe(false);
    http.verify();
  });

  const button = (root: HTMLElement, label: string, index = 0) =>
    Array.from(root.querySelectorAll<HTMLButtonElement>('tbody button')).filter(item => item.textContent?.trim() === label)[index];
  async function openEditor(rows: unknown[]) {
    const opened = open(rows);
    button(opened.root, 'Modifier').click();
    opened.fixture.detectChanges();
    await opened.fixture.whenStable();
    const submit = () => {
      opened.root.querySelector('app-import-editor form')!
        .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      opened.fixture.detectChanges();
      const confirm = Array.from(opened.root.querySelectorAll<HTMLButtonElement>('app-import-editor .recap button'))
        .find(item => item.textContent?.includes('Confirmer'));
      confirm?.click();
      opened.fixture.detectChanges();
    };
    return { ...opened, submit };
  }

  it('edits an import, replaces the row with the saved one and then uses its new revision', async () => {
    const { fixture, http, root, submit } = await openEditor([row(1, 'Déploiements', 'active'), row(2, 'Projets', 'active')]);
    expect(root.querySelector('app-import-editor h2')?.textContent).toContain('Modifier l’import « Déploiements »');
    expect(Array.from(root.querySelectorAll<HTMLButtonElement>('tbody button')).every(item => item.disabled)).toBe(true);
    const name = root.querySelector<HTMLInputElement>('app-import-editor input[name="name"]')!;
    name.value = 'Déploiements 2';
    name.dispatchEvent(new Event('input', { bubbles: true }));
    submit();
    const change = http.expectOne(`${importsUrl('prod')}/1`);
    expect(change.request.method).toBe('PUT');
    expect(change.request.body.revision).toBe(1);
    expect(change.request.body.definition).toMatchObject({
      name: 'Déploiements 2', method: 'GET', path: '/api/1', items_path: 'content', pagination: 'page_size',
    });
    fixture.detectChanges();
    expect(root.querySelector<HTMLButtonElement>('app-import-editor button[type="submit"]')?.disabled).toBe(true);
    const saved = row(1, 'Déploiements', 'active');
    change.flush({ ...saved, revision: 2, definition: { ...saved.definition, name: 'Déploiements 2' } });
    fixture.detectChanges();
    expect(root.querySelector('app-import-editor')).toBeNull();
    expect(root.querySelector('tbody')?.textContent).toContain('Déploiements 2');
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Import « Déploiements 2 » modifié.');
    expect(Array.from(root.querySelectorAll<HTMLButtonElement>('tbody button')).some(item => item.disabled)).toBe(false);
    button(root, 'Suspendre').click();
    expect(http.expectOne(`${importsUrl('prod')}/1/state`).request.body).toEqual({ state: 'suspended', revision: 2 });
    http.verify();
  });

  it('keeps the editor open with the refusal of the server when the change is refused', async () => {
    const { fixture, http, root, submit } = await openEditor([row(1, 'Déploiements', 'active')]);
    submit();
    http.expectOne(`${importsUrl('prod')}/1`).flush(
      { detail: 'Le contrat de collecte de l’import « Déploiements » ne peut pas être changé.' },
      { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    const alert = root.querySelector('app-import-editor [role="alert"]');
    expect(alert?.textContent).toContain('Impossible d’enregistrer l’import « Déploiements ».');
    expect(alert?.textContent).toContain('Le contrat de collecte de l’import « Déploiements » ne peut pas être changé.');
    expect(root.querySelector<HTMLButtonElement>('app-import-editor button[type="submit"]')?.disabled).toBe(false);
    expect(root.querySelector('[role="status"]')).toBeNull();
    http.verify();
  });

  it('reloads the list and closes the editor when another session changed the import', async () => {
    const { fixture, http, root, submit } = await openEditor([row(1, 'Déploiements', 'active')]);
    submit();
    http.expectOne(`${importsUrl('prod')}/1`)
      .flush({ detail: 'Import modifié ailleurs : rechargez la liste.' }, { status: 409, statusText: 'Conflict' });
    http.expectOne(importsUrl('prod')).flush([{ ...row(1, 'Déploiements', 'suspended'), revision: 4 }]);
    fixture.detectChanges();
    expect(root.querySelector('app-import-editor')).toBeNull();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('a été modifié ailleurs : la liste a été rechargée');
    expect(root.querySelector('tbody')?.textContent).toContain('Suspendu');
    http.verify();
  });

  it('closes the editor without any request when the edit is cancelled', async () => {
    const { fixture, http, root } = await openEditor([row(1, 'Déploiements', 'active')]);
    Array.from(root.querySelectorAll<HTMLButtonElement>('app-import-editor .form-actions button'))
      .find(item => item.textContent?.trim() === 'Annuler')!.click();
    fixture.detectChanges();
    expect(root.querySelector('app-import-editor')).toBeNull();
    expect(button(root, 'Modifier').disabled).toBe(false);
    http.verify();
  });

  const manual = (id: number, name: string) => ({ ...row(id, name, 'active'), manifest_ref: null });
  const labelled = (root: HTMLElement, label: string) =>
    Array.from(root.querySelectorAll<HTMLButtonElement>('button')).find(item => item.textContent?.trim() === label)!;
  const fillEditor = (root: HTMLElement, values: Record<string, string>) => {
    for (const [name, value] of Object.entries(values)) {
      const input = root.querySelector<HTMLInputElement>(`app-import-editor input[name="${name}"]`)!;
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
  };
  const submitEditor = (fixture: { detectChanges(): void }, root: HTMLElement) => {
    root.querySelector('app-import-editor form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    fixture.detectChanges();
    const confirm = Array.from(root.querySelectorAll<HTMLButtonElement>('app-import-editor .recap button'))
      .find(item => item.textContent?.includes('Confirmer'));
    confirm?.click();
    fixture.detectChanges();
  };

  it('adds a manually defined import at the end of the list', async () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    labelled(root, 'Ajouter un import').click();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(root.querySelector('app-import-editor h2')?.textContent).toContain('Ajouter un import');
    fillEditor(root, { name: 'Projets', path: '/iaas/api/projects' });
    submitEditor(fixture, root);
    const creation = http.expectOne(importsUrl('prod'));
    expect(creation.request.method).toBe('POST');
    expect(creation.request.body.definition).toMatchObject({
      name: 'Projets', method: 'GET', path: '/iaas/api/projects', schedule: '*/5 * * * *',
    });
    expect(creation.request.body.revision).toBeUndefined();
    const created = manual(7, 'Projets');
    creation.flush({ ...created, position: 1, definition: { ...created.definition, name: 'Projets', path: '/iaas/api/projects' } }, { status: 201, statusText: 'Created' });
    fixture.detectChanges();
    expect(root.querySelector('app-import-editor')).toBeNull();
    const lines = Array.from(root.querySelectorAll('tbody tr')).map(line => line.querySelector('td')?.textContent?.trim());
    expect(lines).toEqual(['Déploiements', 'Projets']);
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Import « Projets » ajouté à la liste de l’instance (actif).');
    expect(root.querySelectorAll('tbody tr')[1].textContent).toContain('Retirer');
    expect(root.querySelectorAll('tbody tr')[0].textContent).not.toContain('Retirer');
    http.verify();
  });

  it('keeps the editor open with the refusal of the server when the import cannot be added', async () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    labelled(root, 'Ajouter un import').click();
    fixture.detectChanges();
    await fixture.whenStable();
    fillEditor(root, { name: 'Doublon', path: '/api/1' });
    submitEditor(fixture, root);
    http.expectOne(importsUrl('prod')).flush(
      { detail: 'Cette méthode et cet endpoint sont déjà dans la liste.' },
      { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    const alert = root.querySelector('app-import-editor [role="alert"]');
    expect(alert?.textContent).toContain('Impossible d’ajouter l’import « Doublon ». Cette méthode et cet endpoint sont déjà dans la liste.');
    expect(root.querySelectorAll('tbody tr').length).toBe(1);
    http.verify();
  });

  it('prefills the editor from an OpenAPI operation that is not in the list yet', async () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active')]);
    const input = root.querySelector<HTMLInputElement>('input[type="file"]')!;
    Object.defineProperty(input, 'files', { configurable: true, value: [new File(['{}'], 'api.json')] });
    input.dispatchEvent(new Event('change', { bubbles: true }));
    http.expectOne('/integrations/models/vra/openapi').flush([
      { name: 'Existing', method: 'GET', path: '/api/1' },
      { name: 'Projects', method: 'GET', path: '/projects' },
    ]);
    fixture.detectChanges();
    const operations = Array.from(root.querySelectorAll('.operations li'));
    expect(operations[0].textContent).toContain('déjà dans la liste');
    expect(operations[0].querySelector('button')).toBeNull();
    operations[1].querySelector('button')!.click();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(root.querySelector<HTMLInputElement>('app-import-editor input[name="name"]')?.value).toBe('Projects');
    expect(root.querySelector<HTMLInputElement>('app-import-editor input[name="path"]')?.value).toBe('/projects');
    submitEditor(fixture, root);
    expect(http.expectOne(importsUrl('prod')).request.body.definition)
      .toMatchObject({ name: 'Projects', method: 'GET', path: '/projects', schedule: '*/5 * * * *' });
    http.verify();
  });

  it('removes a manual import only after a confirmation and with its revision', () => {
    const { fixture, http, root } = open([row(1, 'Déploiements', 'active'), { ...manual(2, 'Projets'), revision: 3 }]);
    expect(button(root, 'Retirer')).toBeDefined();
    expect(root.querySelectorAll('tbody tr')[0].textContent).not.toContain('Retirer');
    button(root, 'Retirer').click();
    fixture.detectChanges();
    http.expectNone(r => r.method === 'DELETE');
    expect(root.querySelector('.delete-confirmation')?.textContent).toContain('Retirer « Projets » ?');
    expect(Array.from(root.querySelectorAll<HTMLButtonElement>('tbody button'))
      .filter(item => !['Conserver les données', 'Supprimer aussi les données', 'Annuler'].includes(item.textContent?.trim() ?? ''))
      .every(item => item.disabled)).toBe(true);
    const refresh = vi.spyOn(menuSummaryStub, 'refresh');
    button(root, 'Conserver les données').click();
    const removal = http.expectOne(`${importsUrl('prod')}/2?revision=3`);
    expect(removal.request.method).toBe('DELETE');
    removal.flush({ message: 'Import retiré. Données conservées.' });
    fixture.detectChanges();
    expect(Array.from(root.querySelectorAll('tbody tr')).map(line => line.querySelector('td')?.textContent?.trim()))
      .toEqual(['Déploiements']);
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Données conservées.');
    expect(refresh).toHaveBeenCalledWith('vra');
    http.verify();
  });

  it('purges the collected data when the removal asks for it', () => {
    const { fixture, http, root } = open([manual(2, 'Projets')]);
    button(root, 'Retirer').click();
    fixture.detectChanges();
    button(root, 'Supprimer aussi les données').click();
    const removal = http.expectOne(`${importsUrl('prod')}/2?revision=1&purge=true`);
    expect(removal.request.method).toBe('DELETE');
    removal.flush({ message: 'Import retiré ; données collectées et état de collecte supprimés.' });
    fixture.detectChanges();
    expect(root.querySelectorAll('tbody tr').length).toBe(0);
    expect(root.textContent).toContain('Aucun import pour cette instance.');
    expect(root.querySelector('[role="status"]')?.textContent).toContain('données collectées supprimées');
    http.verify();
  });

  it('does not remove anything when the confirmation is cancelled', () => {
    const { fixture, http, root } = open([manual(2, 'Projets')]);
    button(root, 'Retirer').click();
    fixture.detectChanges();
    button(root, 'Annuler').click();
    fixture.detectChanges();
    expect(root.querySelector('.delete-confirmation')).toBeNull();
    expect(button(root, 'Retirer').disabled).toBe(false);
    http.verify();
  });

  it('reloads the list when the import to remove was changed elsewhere', () => {
    const { fixture, http, root } = open([manual(2, 'Projets')]);
    button(root, 'Retirer').click();
    fixture.detectChanges();
    button(root, 'Conserver les données').click();
    http.expectOne(`${importsUrl('prod')}/2?revision=1`)
      .flush({ detail: 'Import modifié ailleurs : rechargez la liste.' }, { status: 409, statusText: 'Conflict' });
    http.expectOne(importsUrl('prod')).flush([{ ...manual(2, 'Projets'), state: 'suspended', revision: 2 }]);
    fixture.detectChanges();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain('a été modifié ailleurs : la liste a été rechargée');
    expect(root.textContent).toContain('Suspendu');
    expect(root.querySelector('.delete-confirmation')).toBeNull();
    http.verify();
  });
});
