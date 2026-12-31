import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { BehaviorSubject } from 'rxjs';
import { InstanceAdminPage } from './instance-admin-page';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('Instance administration declared by a package', () => {
  const model = { ...inventoryModels[1], instance_fields: [
    { name: 'address', type: 'text', label: 'Adresse du labo' },
    { name: 'access_key', type: 'password', label: 'Clé privée' },
  ] };
  const row = { account_key: 'site-7', name: 'Paris', address: 'lab.example.test' };
  const url = '/cred/integrations/lab';
  let fixture: ComponentFixture<InstanceAdminPage>;
  let http: HttpTestingController;
  let el: HTMLElement;
  let params: BehaviorSubject<ReturnType<typeof convertToParamMap>>;

  beforeEach(async () => {
    params = new BehaviorSubject(convertToParamMap({ modelId: 'lab' }));
    TestBed.configureTestingModule({ imports: [InstanceAdminPage], providers: [
      provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, { provide: MenuSummaryService, useValue: menuSummaryStub }, { provide: MenuSummaryService, useValue: menuSummaryStub },
      { provide: ActivatedRoute, useValue: { paramMap: params, snapshot: { paramMap: params.value } } },
    ] });
    fixture = TestBed.createComponent(InstanceAdminPage);
    el = fixture.nativeElement;
    http = TestBed.inject(HttpTestingController);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush([model]);
    http.expectOne(url).flush([row]);
    fixture.detectChanges();
    await fixture.whenStable();
  });

  afterEach(() => http.verify());

  function button(text: string) { return Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes(text))!; }
  async function click(text: string) {
    let target = button(text);
    if (!target) {
      // Bouton d'action de ligne : ouvrir d'abord le menu « ⋯ » de la ligne.
      button('⋯').click(); fixture.detectChanges();
      target = button(text);
    }
    target!.click(); fixture.detectChanges(); await fixture.whenStable();
  }
  function input(name: string) { return el.querySelector<HTMLInputElement>(`input[name="${name}"]`)!; }
  async function fill(name: string, value: string) {
    const field = input(name);
    field.value = value; field.dispatchEvent(new Event('input'));
    fixture.detectChanges(); await fixture.whenStable();
  }

  it('groups the row actions behind one ellipsis button that expands an inline menu', async () => {
    const trigger = button('⋯');
    expect(trigger.getAttribute('aria-label')).toContain(row.name);
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(el.querySelector('.row-actions')).toBeNull();
    trigger.click();
    fixture.detectChanges();
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    const menu = el.querySelector('.row-actions .menu')!;
    const items = Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'))
      .map(item => item.textContent?.trim());
    expect(items).toEqual(['Modifier', 'Tester la connexion enregistrée', 'État des collectes', 'Supprimer']);
  });

  it('toggles the visibility of a password field in the editor', async () => {
    await click('Modifier');
    const field = input('access_key');
    expect(field.type).toBe('password');
    const toggle = Array.from(el.querySelectorAll<HTMLButtonElement>('.toggle-visibility'))
      .find(b => b.getAttribute('aria-label')?.includes('Clé privée'))!;
    toggle.click();
    fixture.detectChanges();
    expect(field.type).toBe('text');
    toggle.click();
    fixture.detectChanges();
    expect(field.type).toBe('password');
  });

  it('tests a connection independently, then updates using the model URL, without showing secrets', async () => {
    expect(el.textContent).toContain(row.address);
    expect(el.textContent).not.toContain('Clé privée');
    await click('Modifier');
    expect(input('address').value).toBe(row.address);
    expect(input('access_key').type).toBe('password');
    expect(input('access_key').value).toBe('');
    expect(button('Tester sans enregistrer').disabled).toBe(true);
    await fill('access_key', 'test-value');
    await click('Tester sans enregistrer');
    const test = http.expectOne({ method: 'POST', url: `${url}/test` });
    expect(test.request.body).toEqual({ name: row.name, address: row.address, access_key: 'test-value' });
    test.flush({ account_key: row.account_key });
    fixture.detectChanges();
    expect(el.textContent).toContain('Aucune modification enregistrée');
    await click('Vérifier la connexion et enregistrer');
    const update = http.expectOne({ method: 'PUT', url: `${url}/site-7` });
    update.flush({ detail: { error: 'Connexion refusée.' } }, { status: 400, statusText: 'Bad Request' });
    fixture.detectChanges();
    expect(el.querySelector('form')).not.toBeNull();
    expect(el.textContent).toContain('Connexion refusée.');
    expect(el.textContent).not.toContain('test-value');
  });

  it('tests the saved connection from the instance row and reports its error', async () => {
    await click('Tester la connexion enregistrée');
    http.expectOne({ method: 'POST', url: `${url}/site-7/test` }).flush({ account_key: row.account_key });
    fixture.detectChanges();
    expect(el.textContent).toContain(`Connexion vérifiée : ${row.name}.`);
    await click('Tester la connexion enregistrée');
    http.expectOne({ method: 'POST', url: `${url}/site-7/test` }).flush(
      { detail: { error: 'Connexion à vRA impossible : Obtention du jeton vRA : HTTP 400.' } },
      { status: 400, statusText: 'Bad Request' });
    fixture.detectChanges();
    expect(el.textContent).toContain('Obtention du jeton vRA : HTTP 400.');
  });

  it('creates an instance without a source id and reloads the list', async () => {
    await click('Ajouter une instance');
    await fill('name', 'Lyon'); await fill('address', 'autre.test'); await fill('access_key', 'test');
    await click('Vérifier la connexion et créer');
    http.expectOne({ method: 'POST', url }).flush({ ...row, account_key: 'site-8', name: 'Lyon' });
    http.expectOne(url).flush([row, { ...row, account_key: 'site-8', name: 'Lyon' }]);
    fixture.detectChanges();
    expect(el.textContent).toContain('Lyon');
    expect(el.querySelector('form')).toBeNull();
  });

  it('keeps a creation error visible beside the form until the next attempt', async () => {
    await click('Ajouter une instance');
    await fill('name', 'Lyon'); await fill('address', 'autre.test'); await fill('access_key', 'test');
    await click('Vérifier la connexion et créer');
    http.expectOne({ method: 'POST', url }).flush(
      { detail: 'Valeur invalide.' }, { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    expect(el.querySelector('.editor form [role="alert"]')?.textContent).toContain('Valeur invalide.');
    expect(input('address').value).toBe('autre.test');
    await fixture.whenStable();
    fixture.detectChanges();
    expect(el.querySelector('.editor form [role="alert"]')?.textContent).toContain('Valeur invalide.');

    await click('Vérifier la connexion et créer');
    expect(el.querySelector('.editor form [role="alert"]')).toBeNull();
    http.expectOne({ method: 'POST', url }).flush({ ...row, account_key: 'site-8', name: 'Lyon' });
    http.expectOne(url).flush([row, { ...row, account_key: 'site-8', name: 'Lyon' }]);
  });

  it('clears a form error when cancelling the editor', async () => {
    await click('Ajouter une instance');
    await fill('name', 'Lyon'); await fill('address', 'autre.test'); await fill('access_key', 'test');
    await click('Vérifier la connexion et créer');
    http.expectOne({ method: 'POST', url }).flush(
      { detail: 'Valeur invalide.' }, { status: 422, statusText: 'Unprocessable Entity' },
    );
    fixture.detectChanges();
    await click('Annuler');
    expect(el.querySelector('[role="alert"]')).toBeNull();
  });

  it('requires explicit deletion confirmation and keeps the data by default', async () => {
    await click('Supprimer');
    http.expectNone(`${url}/site-7`);
    await click('Conserver les données');
    const request = http.expectOne({ method: 'DELETE', url: `${url}/site-7` });
    expect(request.request.params.has('purge')).toBe(false);
    request.flush({ message: 'Instance supprimée. Données conservées.' });
    http.expectOne(url).flush([]);
    fixture.detectChanges();
    expect(el.textContent).toContain('Données conservées');
    expect(el.textContent).toContain('Aucune instance configurée');
  });

  it('purges the collected data when the deletion asks for it', async () => {
    await click('Supprimer');
    await click('Supprimer aussi les données');
    const request = http.expectOne(req => req.method === 'DELETE' && req.url === `${url}/site-7`);
    expect(request.request.params.get('purge')).toBe('true');
    request.flush({ message: 'Instance supprimée ; données collectées supprimées.' });
    http.expectOne(url).flush([]);
    fixture.detectChanges();
    expect(el.textContent).toContain('données collectées supprimées');
  });

  it('shows verified collection times and pending child work for the selected instance', async () => {
    await click('État des collectes');
    const request = http.expectOne('/integrations/models/lab/instances/site-7/collection');
    const success = {
      status: 'SUCCESS', mode: 'bootstrap', started_at: '2026-11-20T12:00:00Z',
      finished_at: '2026-11-20T12:01:00Z', error_type: null, unavailable_deleted_parents: 0,
      recovered_from_deleted_parents: 0, missing_children: 0,
    };
    request.flush({ pending: { resource: 2 }, pending_alert_enabled: true, imports: [{
      import_key: 'one', name: 'Déploiements', method: 'GET', path: '/deployments',
      object_type: 'deployment', state: 'active', executable: true,
      latest: { ...success, mode: 'caught_up', http_requests: 7, list_pages: 3, detail_requests: 4, http_errors: 1,
        duration_ms: 2500 },
      last_success: success, pending: { resource: 2 },
      alerts: ['pending_children', 'stale'], api_calls: { day: 42, week: 300 },
    }] });
    fixture.detectChanges();
    expect(el.textContent).toContain('Dernière collecte publiée');
    expect(el.textContent).toContain('aucune nouvelle requête de collecte');
    expect(el.textContent).toContain('2 obligation(s) enfant en attente');
    expect(el.textContent).toContain('dépasse le seuil global');
    expect(el.textContent).toContain('42 appel(s) / 24 h');
    expect(el.textContent?.replace(/\s+/g, ' ')).toContain(
      'Requêtes du dernier passage : 7 (3 page(s) de liste, 4 détail(s), 1 erreur(s)) · durée 2.5 s');
    expect(el.textContent?.replace(/\s+/g, ' ')).toContain('42 sur 24 h · 300 sur 7 jours');
  });

  it('reports an error when the collection status cannot be loaded', async () => {
    await click('État des collectes');
    http.expectOne('/integrations/models/lab/instances/site-7/collection')
      .flush('Unavailable', { status: 503, statusText: 'Unavailable' });
    fixture.detectChanges();
    expect(el.querySelector('[role="alert"]')?.textContent).toContain('HTTP 503');
    await click('Actualiser');
    http.expectOne('/integrations/models/lab/instances/site-7/collection')
      .flush({ pending: {}, pending_alert_enabled: false, imports: [] });
    fixture.detectChanges();
    expect(el.textContent).toContain('Aucun import configuré pour cette instance.');
  });

  it('distinguishes partial publication from a complete collection', async () => {
    await click('État des collectes');
    http.expectOne('/integrations/models/lab/instances/site-7/collection').flush({
      pending: {}, pending_alert_enabled: true, imports: [{
        import_key: 'one', name: 'Requests', method: 'GET', path: '/requests',
        object_type: 'request', state: 'active', executable: true, pending: {}, last_success: null,
        latest: {
          status: 'PARTIAL', mode: 'full', started_at: '2026-11-20T12:00:00Z',
          finished_at: '2026-11-20T12:01:00Z', error_type: null, unavailable_deleted_parents: 2,
          recovered_from_deleted_parents: 0, missing_children: 0,
        },
        alerts: ['partial'],
      }, {
        import_key: 'two', name: 'Non configuré', method: 'GET', path: '/other',
        object_type: '', state: 'active', executable: false, pending: {}, latest: null, last_success: null, alerts: [],
      }],
    });
    fixture.detectChanges();
    expect(el.textContent).toContain('Dernière collecte partielle');
    expect(el.textContent).toContain('2 déploiement(s) supprimé(s) inaccessibles');
    expect(el.textContent).toContain('Requests publiées partiellement');
    await click('À examiner (1)');
    expect(el.querySelectorAll('.collection-item').length).toBe(1);
    expect(el.querySelector('.collection-item')?.textContent).toContain('Requests');
    await click('Tous (2)');
    expect(el.querySelectorAll('.collection-item').length).toBe(2);
  });

  it('labels a suspended import and keeps it out of the imports to examine', async () => {
    await click('État des collectes');
    http.expectOne('/integrations/models/lab/instances/site-7/collection').flush({
      pending: {}, pending_alert_enabled: true, imports: [{
        import_key: 'one', name: 'Projets', method: 'GET', path: '/projects',
        object_type: 'project', state: 'suspended', executable: true, pending: {}, last_success: null,
        latest: null, alerts: [],
      }, {
        import_key: 'two', name: 'Tags', method: 'GET', path: '/tags',
        object_type: 'tag', state: 'active', executable: true, pending: {}, last_success: null,
        latest: null, alerts: [],
      }],
    });
    fixture.detectChanges();
    const items = Array.from(el.querySelectorAll('.collection-item'));
    expect(items[0].querySelector('.run-label')?.textContent).toContain('Suspendu');
    expect(items[0].textContent).toContain('Import suspendu : il n’est plus collecté.');
    expect(items[1].querySelector('.run-label')?.textContent).toContain('Sans passage vérifié');
    await click('À examiner (1)');
    expect(el.querySelectorAll('.collection-item').length).toBe(1);
    expect(el.querySelector('.collection-item')?.textContent).toContain('Tags');
  });

  it('rejects a collection status whose import state is unknown', async () => {
    await click('État des collectes');
    http.expectOne('/integrations/models/lab/instances/site-7/collection').flush({
      pending: {}, pending_alert_enabled: false, imports: [{
        import_key: 'one', name: 'Projets', method: 'GET', path: '/projects',
        object_type: 'project', state: 'excluded', executable: true, pending: {}, last_success: null,
        latest: null, alerts: [],
      }],
    });
    fixture.detectChanges();
    expect(el.querySelector('[role="alert"]')?.textContent).toContain('Réponse de l’état des collectes invalide.');
    expect(el.querySelectorAll('.collection-item').length).toBe(0);
  });

  it('reports deleted deployments completed from their last request', async () => {
    await click('État des collectes');
    http.expectOne('/integrations/models/lab/instances/site-7/collection').flush({
      pending: {}, pending_alert_enabled: true, imports: [{
        import_key: 'one', name: 'Requests', method: 'GET', path: '/requests',
        object_type: 'request', state: 'active', executable: true, pending: {}, last_success: null,
        latest: {
          status: 'SUCCESS', mode: 'parent_delta', started_at: '2026-11-20T12:00:00Z',
          finished_at: '2026-11-20T12:01:00Z', error_type: null, unavailable_deleted_parents: 2,
          recovered_from_deleted_parents: 1, missing_children: 3,
        },
        alerts: [],
      }],
    });
    fixture.detectChanges();
    expect(el.textContent).toContain('Dernier passage réussi');
    expect(el.textContent).toContain('2 déploiement(s) supprimé(s) sans historique source');
    expect(el.textContent).toContain('1 dernière(s) request(s) reprise(s)');
    expect(el.textContent).toContain('3 parent(s) sans document associé');
    expect(el.textContent).not.toContain('inaccessibles');
  });

  it('drops the old form and refuses an undeclared package when the route changes', async () => {
    await click('Ajouter une instance');
    params.next(convertToParamMap({ modelId: 'unknown' })); fixture.detectChanges();
    expect(el.querySelector('form')).toBeNull();
    expect(el.textContent).toContain('Administration indisponible');
    http.expectNone('/cred/integrations/unknown');
  });
});

describe('Instance administration with package settings and saved-token tests', () => {
  const model = { ...inventoryModels[1], connection_test: 'after_save', instance_fields: [
    { name: 'address', type: 'text', label: 'Adresse' },
    { name: 'access_key', type: 'password', label: 'Token' },
  ], settings_fields: [
    { name: 'reminder_days', type: 'integer', label: 'Rappel en jours', minimum: 0, maximum: 365, default: 14 },
  ] };
  const row = { account_key: 'site-7', name: 'Paris', address: 'lab.example.test', alerts: ['Token proche de son expiration.'] };
  const url = '/cred/integrations/lab';
  let fixture: ComponentFixture<InstanceAdminPage>;
  let http: HttpTestingController;
  let el: HTMLElement;

  beforeEach(async () => {
    TestBed.configureTestingModule({ imports: [InstanceAdminPage], providers: [
      provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, { provide: MenuSummaryService, useValue: menuSummaryStub },
      { provide: ActivatedRoute, useValue: {
        paramMap: new BehaviorSubject(convertToParamMap({ modelId: 'lab' })),
        snapshot: { paramMap: convertToParamMap({ modelId: 'lab' }) },
      } },
    ] });
    fixture = TestBed.createComponent(InstanceAdminPage);
    el = fixture.nativeElement;
    http = TestBed.inject(HttpTestingController);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush([model]);
    http.expectOne(url).flush([row]);
    http.expectOne(`${url}/settings`).flush({ revision: 0, values: { reminder_days: 14 } });
    fixture.detectChanges();
    await fixture.whenStable();
  });

  afterEach(() => http.verify());

  it('updates the shared reminder and displays the instance warning', async () => {
    expect(el.textContent).toContain(row.alerts[0]);
    const input = el.querySelector<HTMLInputElement>('input[name="reminder_days"]')!;
    input.value = '30';
    input.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    await fixture.whenStable();
    Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes('Enregistrer la configuration'))!.click();
    const save = http.expectOne({ method: 'PUT', url: `${url}/settings` });
    expect(save.request.body).toEqual({ revision: 0, values: { reminder_days: 30 } });
    save.flush({ revision: 1, values: { reminder_days: 30 } });
    http.expectOne(url).flush([row]);
    http.expectOne(`${url}/settings`).flush({ revision: 1, values: { reminder_days: 30 } });
    fixture.detectChanges();
    expect(el.textContent).toContain('Configuration du package enregistrée');
  });

  it('tests only the saved instance so a rotated token can be persisted', async () => {
    const find = (text: string) => Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes(text))!;
    find('⋯').click();
    fixture.detectChanges();
    find('Tester la connexion enregistrée').click();
    http.expectOne({ method: 'POST', url: `${url}/site-7/test` }).flush({ account_key: 'site-7' });
    fixture.detectChanges();
    expect(el.textContent).toContain('Connexion vérifiée');
    find('⋯').click();
    fixture.detectChanges();
    find('Modifier').click();
    fixture.detectChanges();
    expect(el.textContent).toContain('La connexion est vérifiée à l’enregistrement');
    expect(el.textContent).not.toContain('Tester sans enregistrer');
  });
});

describe('Instance form defaults and managed mock credentials', () => {
    const model = { ...inventoryModels[1], connection_test: 'after_save', instance_defaults: true, instance_fields: [
      { name: 'server', type: 'text', label: 'Serveur', hint: 'Adresse du serveur.' },
      { name: 'refresh_token', type: 'password', label: 'Token', hint: 'Géré automatiquement en mode mock.' },
      { name: 'reminder_days', type: 'number', label: 'Rappel après (jours)', hint: 'Délai propre à cette instance.' },
    ] };
    const row = { account_key: 'site-7', name: 'Paris', server: 'http://mock:8080', reminder_days: '30',
      status_message: 'Rappel du token dans 12 jour(s).' };
    const defaults = { values: { server: row.server, reminder_days: '90' }, managed_fields: ['server', 'refresh_token'] };
    const url = '/cred/integrations/lab';
    let fixture: ComponentFixture<InstanceAdminPage>;
    let http: HttpTestingController;
    let el: HTMLElement;

    beforeEach(async () => {
      TestBed.configureTestingModule({ imports: [InstanceAdminPage], providers: [
        provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: ActivatedRoute, useValue: { paramMap: new BehaviorSubject(convertToParamMap({ modelId: 'lab' })) } },
      ] });
      fixture = TestBed.createComponent(InstanceAdminPage);
      el = fixture.nativeElement;
      http = TestBed.inject(HttpTestingController);
      fixture.detectChanges();
      http.expectOne('/integrations/models').flush([model]);
      http.expectOne(url).flush([row]);
      fixture.detectChanges();
      await fixture.whenStable();
    });
    afterEach(() => http.verify());

    function button(text: string) { return Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes(text))!; }
    function input(name: string) { return el.querySelector<HTMLInputElement>(`input[name="${name}"]`)!; }
    async function click(text: string) {
      let target = button(text);
      if (!target) {
        button('⋯').click(); fixture.detectChanges();
        target = button(text);
      }
      target!.click(); fixture.detectChanges(); await fixture.whenStable();
    }
    async function fill(name: string, value: string) {
      input(name).value = value;
      input(name).dispatchEvent(new Event('input'));
      fixture.detectChanges(); await fixture.whenStable();
    }

    it('prefills the server and a masked token without sending their display values', async () => {
      await click('Ajouter une instance');
      expect(button('Enregistrer').disabled).toBe(true);
      http.expectOne(`${url}/defaults`).flush(defaults);
      fixture.detectChanges(); await fixture.whenStable();
      expect(input('server').value).toBe(row.server);
      expect(input('server').disabled).toBe(true);
      expect(input('refresh_token').type).toBe('password');
      expect(input('refresh_token').value).toBe('********');
      expect(input('refresh_token').disabled).toBe(true);
      expect(input('reminder_days').type).toBe('number');
      expect(input('reminder_days').value).toBe('90');
      expect(el.textContent).toContain('Délai propre à cette instance.');
      await fill('name', 'Lyon'); await fill('reminder_days', '45');
      await click('Enregistrer');
      const request = http.expectOne({ method: 'POST', url });
      expect(request.request.body).toEqual({ name: 'Lyon', reminder_days: '45' });
      request.flush({ ...row, name: 'Lyon', reminder_days: '45' });
      http.expectOne(url).flush([row]);
      fixture.detectChanges();
      expect(el.textContent).toContain('Connexion vérifiée. Instance enregistrée.');
    });

    it('keeps the existing instance interval and displays its remaining days', async () => {
      expect(el.textContent).toContain(row.status_message);
      await click('Modifier');
      http.expectOne(`${url}/defaults?instance_id=site-7`).flush(defaults);
      fixture.detectChanges(); await fixture.whenStable();
      expect(input('reminder_days').value).toBe('30');
      expect(el.textContent).not.toContain('Configuration du package');
    });

    it('reports a defaults failure and prevents saving an incomplete mock configuration', async () => {
      await click('Ajouter une instance');
      http.expectOne(`${url}/defaults`).flush(
        { detail: 'Secret mock indisponible.' }, { status: 503, statusText: 'Unavailable' },
      );
      fixture.detectChanges(); await fixture.whenStable();
      expect(el.textContent).toContain('Secret mock indisponible.');
      await fill('name', 'Lyon'); await fill('server', row.server);
      await fill('refresh_token', 'manual'); await fill('reminder_days', '90');
      expect(button('Enregistrer').disabled).toBe(true);
    });
});
