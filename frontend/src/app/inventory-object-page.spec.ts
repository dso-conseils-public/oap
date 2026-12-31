import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { routes } from './app.routes';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('InventoryObjectPage', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, provideRouter(routes)],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it.each([
    ['deployment', { id: 'same', name: 'Deploy', nested: { x: 1 } }],
    ['resource', { id: 'same', name: 'Resource', nested: { x: 1 } }],
  ])('loads a %s in its integration and displays its current document', async (type, data) => {
    const harness = await RouterTestingHarness.create(`/object/${type}?id=same&integration=instance-a`);
    http.expectOne('/integrations/models').flush(inventoryModels);
    const request = http.expectOne(req => req.url === `/inventory/vra/${type}/objects/same/related`);
    expect(request.request.params.get('instance')).toBe('instance-a');
    request.flush({ data: { ...data, instance_id: 'instance-a' }, relations: { resources: [] } });
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('lecture seule');
    expect(harness.routeNativeElement?.textContent).toContain(data.name);
    expect(harness.routeNativeElement?.textContent).toContain('nested');
    expect(harness.routeNativeElement?.querySelector('app-json-form')).toBeTruthy();
  });

  it('reports an ambiguous identifier and permits retry', async () => {
    const harness = await RouterTestingHarness.create('/object/deployment?id=same');
    http.expectOne('/integrations/models').flush(inventoryModels);
    http.expectOne('/inventory/vra/deployment/objects/same/related').flush({}, { status: 409, statusText: 'Conflict' });
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('Plusieurs instances');
    harness.routeNativeElement!.querySelector<HTMLButtonElement>('[role="alert"] button')!.click();
    http.expectOne('/inventory/vra/deployment/objects/same/related').flush({
      data: { id: 'same', name: 'Deploy' }, relations: { resources: [] },
    });
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('app-json-form')).toBeTruthy();
  });

  it('links back to the inventory keeping instance and filter mode', async () => {
    const harness = await RouterTestingHarness.create('/object/deployment?id=same&integration=instance-a');
    http.expectOne('/integrations/models').flush(inventoryModels);
    const request = http.expectOne(req =>
      req.url === '/inventory/vra/deployment/objects/same/related' && req.params.get('instance') === 'instance-a');
    request.flush({ data: { id: 'same', name: 'Deploy', instance_id: 'instance-a' }, relations: { resources: [] } });
    harness.detectChanges();
    const back = harness.routeNativeElement?.querySelector('a.back-link') as HTMLAnchorElement;
    expect(back?.textContent).toContain('Retour à l’inventaire');
    expect(back?.getAttribute('href')).toContain('/inventory/vra/deployment');
    expect(back?.getAttribute('href')).toContain('instance=instance-a');
  });

  it('offers the instance choices when the identifier is requested without instance', async () => {
    const harness = await RouterTestingHarness.create('/object/deployment?id=same');
    http.expectOne('/integrations/models').flush(inventoryModels);
    http.expectOne('/inventory/vra/deployment/objects/same/related').flush({
      detail: {
        message: 'Plusieurs instances contiennent potentiellement cet identifiant : précisez ?instance=.',
        instances: [{ id: 'instance-a', name: 'vra1' }, { id: 'instance-b', name: 'vra2' }],
      },
    }, { status: 409, statusText: 'Conflict' });
    harness.detectChanges();
    const nav = harness.routeNativeElement?.querySelector('nav[aria-label="Choisir l\'instance"]');
    expect(nav?.textContent).toContain('vra1');
    expect(nav?.textContent).toContain('vra2');
    const link = nav?.querySelector('a');
    expect(link?.getAttribute('href')).toContain('instance=instance-a');
  });

  it('rejects missing identifiers without requesting an object', async () => {
    const harness = await RouterTestingHarness.create('/object/resource');
    http.expectOne('/integrations/models').flush(inventoryModels);
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('identifiant de l’objet invalide');
    http.expectNone(req => req.url.startsWith('/inventory/'));
  });

  it('renders a new object type and its declared relations with instance-scoped links', async () => {
    const harness = await RouterTestingHarness.create('/inventory/lab/group/object?id=group%2F1&instance=instance-a');
    http.expectOne('/integrations/models').flush(inventoryModels);
    const request = http.expectOne(req => req.url === '/inventory/lab/group/objects/group%2F1/related');
    expect(request.request.params.get('instance')).toBe('instance-a');
    request.flush({
      data: { id: 'group/1', instance_id: 'instance-a', custom: { unknown: 42 } },
      relations: { members: [{ id: 'asset / 1', instance_id: 'instance-a' }] },
    });
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Groupes');
    const section = harness.routeNativeElement!.querySelector<HTMLDetailsElement>('app-json-form details')!;
    section.open = true;
    section.dispatchEvent(new Event('toggle'));
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('unknown');
    expect(harness.routeNativeElement?.querySelector('.relations h2')?.textContent).toBe('Équipements du groupe');
    const link = harness.routeNativeElement!.querySelector<HTMLAnchorElement>('.relations a')!;
    const url = new URL(link.href);
    expect(url.pathname).toBe('/inventory/lab/asset/object');
    expect(url.searchParams.get('id')).toBe('asset / 1');
    expect(url.searchParams.get('instance')).toBe('instance-a');
  });

  it('does not render a document from another instance', async () => {
    const harness = await RouterTestingHarness.create('/inventory/lab/asset/object?id=same&instance=a');
    http.expectOne('/integrations/models').flush(inventoryModels);
    http.expectOne(req => req.url === '/inventory/lab/asset/objects/same/related').flush({
      data: { id: 'same', instance_id: 'b' }, relations: {},
    });
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('app-json-form')).toBeNull();
    expect(harness.routeNativeElement?.textContent).toContain('Impossible de charger le document');
  });
});
