import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, computed, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { Layout } from './layout';
import { inventoryModels } from './inventory-fixtures';
import { SessionService } from './session.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

@Component({ imports: [Layout], template: '<app-layout tenant="OAP autre"><main>Autre page</main></app-layout>' })
class PageHost {}

const sessionRole = signal<'admin' | 'anonymous'>('admin');
const sessionStub = {
  role: sessionRole,
  username: signal<string | null>('admin'),
  adminEnabled: signal(true),
  isAdmin: computed(() => sessionRole() === 'admin'),
  ensureLoaded: () => undefined,
  ready: Promise.resolve(),
};

describe('Layout', () => {
  let http: HttpTestingController;
  beforeEach(() => {
    localStorage.removeItem('oap.theme');
    localStorage.removeItem('oap.menu');
    localStorage.removeItem('oap.menu.integration');
    sessionStub.role.set('admin');
    sessionStub.username.set('admin');
    TestBed.configureTestingModule({
      imports: [PageHost],
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: SessionService, useValue: sessionStub }],
    });
    http = TestBed.inject(HttpTestingController);
  });
  afterEach(() => {
    http.verify();
    localStorage.removeItem('oap.theme');
    localStorage.removeItem('oap.menu');
    localStorage.removeItem('oap.menu.integration');
  });

  it('shows one integration at a time, remembers the choice and reuses the loaded catalogue', () => {
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush([
      ...inventoryModels, { ...inventoryModels[1], id: 'inactive', name: 'Non installé', package_api: null },
    ]);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.querySelector('header')?.textContent).toContain('OAP autre');
    expect(root.querySelector('main')?.textContent).toBe('Autre page');
    expect(root.querySelector('footer')?.textContent).toContain('Copyright © DSO Conseils 2024');
    const picker = root.querySelector<HTMLSelectElement>('select#menu-integration')!;
    expect(Array.from(picker.options).map(option => option.textContent)).toEqual(['VMware Aria Automation', 'Laboratoire']);
    expect(root.querySelector('a[href="/inventory/vra/deployment"]')).toBeTruthy();
    expect(root.querySelector('a[href="/inventory/lab/asset"]')).toBeNull();
    picker.value = 'lab';
    picker.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(root.querySelector('a[href="/inventory/lab/asset"]')?.textContent).toContain('Équipements');
    expect(root.querySelector('a[href="/inventory/lab/group"]')?.textContent).toContain('Groupes');
    expect(root.querySelector('a[href="/inventory/vra/deployment"]')).toBeNull();
    expect(root.querySelector('a[href="/search"]')).toBeTruthy();
    expect(root.querySelector('nav')?.textContent).not.toContain('Non installé');
    fixture.destroy();
    const next = TestBed.createComponent(PageHost);
    next.detectChanges();
    http.expectNone('/integrations/models');
    expect(next.nativeElement.querySelector('select#menu-integration').value).toBe('lab');
    expect(next.nativeElement.querySelector('a[href="/inventory/lab/asset"]')).toBeTruthy();
  });

  it('reports catalogue failures, permits retry and keeps administration accessible', () => {
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush({}, { status: 503, statusText: 'Unavailable' });
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.textContent).toContain('Impossible de charger les menus');
    expect(root.querySelector('a[href="/admin/integrations"]')).toBeTruthy();
    expect(root.querySelector('a[href="/admin/integrations/alertes"]')).toBeTruthy();
    Array.from(root.querySelectorAll('button')).find(button => button.textContent?.includes('Réessayer les menus'))!.click();
    http.expectOne('/integrations/models').flush([inventoryModels[1]]);
    fixture.detectChanges();
    expect(root.querySelector('[role="alert"]')).toBeNull();
    expect(root.querySelector('a[href="/search"]')).toBeNull();
    expect(root.querySelector('a[href="/inventory/lab/asset"]')).toBeTruthy();
  });

  it('lists each object type once, in the domain of the first segment of its first API path', () => {
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    const model = inventoryModels[0];
    const [base] = model.object_types;
    http.expectOne('/integrations/models').flush([{ ...model,
      object_types: [...model.object_types, { ...base, id: 'action', name: 'Actions ABX' }, { ...base, id: 'note', name: 'Notes' }],
      default_imports: [
        { object_type: 'deployment', path: '/catalog/api/example?source=/vco/' },
        { object_type: 'deployment', path: '/deployment/api/deployments' },
        { object_type: 'resource', path: '/vco/api/example' },
        { object_type: 'resource', path: '/iaas/api/example' },
        { object_type: 'action', path: '/abx/api/actions' },
        { object_type: 'not_a_view', path: '/vco/api/hidden' },
      ] }]);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.querySelector('nav .section-title')?.textContent).toBe('Inventaire · 4 types');
    const groups = Array.from(root.querySelectorAll<HTMLDetailsElement>('nav .side-scroll details'));
    expect(groups.map(group => group.querySelector('summary .lbl')?.textContent))
      .toEqual(['Catalogue', 'Orchestrator (vRO)', 'abx', 'Autres']);
    expect(groups.map(group => group.querySelector('summary .count')?.textContent)).toEqual(['1', '1', '1', '1']);
    expect(groups.every(group => !group.open)).toBe(true);
    const deployment = groups[0].querySelector('a')!;
    expect(deployment.getAttribute('href')).toBe('/inventory/vra/deployment');
    expect(deployment.title).toBe('/catalog/api/example\n/deployment/api/deployments\n0 objet(s)');
    expect(root.querySelectorAll('a[href="/inventory/vra/resource"]').length).toBe(1);
    expect(groups[3].querySelector('a')?.getAttribute('href')).toBe('/inventory/vra/note');
  });

  it('persists theme and collapsed navigation between pages', () => {
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush([]);
    fixture.nativeElement.querySelector('button[aria-label="Changer le thème"]').click();
    fixture.nativeElement.querySelector('button[aria-controls="main-navigation"]').click();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('app-layout').getAttribute('data-theme')).toBe('dark');
    expect(fixture.nativeElement.querySelector('#main-navigation').hidden).toBe(true);
    fixture.destroy();
    const next = TestBed.createComponent(PageHost);
    next.detectChanges();
    expect(next.nativeElement.querySelector('app-layout').getAttribute('data-theme')).toBe('dark');
    expect(next.nativeElement.querySelector('#main-navigation').hidden).toBe(true);
  });

  it('hides administration and shows a login link when anonymous', () => {
    sessionStub.role.set('anonymous');
    sessionStub.username.set(null);
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush(inventoryModels);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.querySelector('a[href="/admin/integrations"]')).toBeNull();
    expect(root.querySelector('nav')?.textContent).not.toContain('Administration');
    expect(root.querySelector('header a[href="/login"]')?.textContent).toContain('Anonyme');
    expect(root.querySelector('header a[href="/logout"]')).toBeNull();
  });

  it('shows the admin username and the logout link when admin', () => {
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush(inventoryModels);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.querySelector('header a[href="/logout"]')?.textContent).toContain('admin');
    expect(root.querySelector('header a[href="/login"]')).toBeNull();
    expect(root.querySelector('a[href="/admin/integrations"]')).toBeTruthy();
  });

  it('reports invalid saved preferences', () => {
    localStorage.setItem('oap.theme', 'invalid');
    localStorage.setItem('oap.menu', 'invalid');
    const fixture = TestBed.createComponent(PageHost);
    fixture.detectChanges();
    http.expectOne('/integrations/models').flush([]);
    expect(fixture.nativeElement.textContent).toContain('Impossible de restaurer le thème');
    expect(fixture.nativeElement.textContent).toContain('Impossible de restaurer le menu');
  });
});
