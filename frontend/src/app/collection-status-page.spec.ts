import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { computed, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { routes } from './app.routes';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';
import { SessionService } from './session.service';

const sessionStub = {
  role: signal<'admin' | 'anonymous'>('admin'),
  username: signal<string | null>('admin'),
  adminEnabled: signal(true),
  isAdmin: computed(() => true),
  ensureLoaded: () => undefined,
  ready: Promise.resolve(),
};

describe('collection status page', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideRouter(routes), provideHttpClient(), provideHttpClientTesting(),
        { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: SessionService, useValue: sessionStub }],
    });
    http = TestBed.inject(HttpTestingController);
  });
  afterEach(() => { http.verify(); menuSummaryStub.reset(); });

  function status(overrides: Record<string, unknown> = {}) {
    return {
      pending: {}, pending_alert_enabled: false,
      imports: [{
        import_key: 'deployments', name: 'Déploiements', method: 'GET', path: '/deployments',
        object_type: 'deployment', state: 'active', executable: true,
        latest: { status: 'SUCCESS', mode: 'full', started_at: '2026-12-31T18:00:00Z',
          finished_at: '2026-12-31T18:00:10Z', error_type: null, unavailable_deleted_parents: 0,
          recovered_from_deleted_parents: 0, missing_children: 0 },
        last_success: { status: 'SUCCESS', mode: 'full', started_at: '2026-12-31T18:00:00Z',
          finished_at: '2026-12-31T18:00:10Z', error_type: null, unavailable_deleted_parents: 0,
          recovered_from_deleted_parents: 0, missing_children: 0 },
        pending: {}, alerts: [], ...overrides,
      }],
    };
  }

  it('lists every instance of the model with its collection summary', async () => {
    const harness = await RouterTestingHarness.create('/admin/integrations/lab/collectes');
    http.expectOne('/integrations/models').flush(inventoryModels);
    harness.detectChanges();
    await harness.fixture.whenStable();
    http.expectOne('/cred/integrations/lab').flush([
      { account_key: 'inst-1', name: 'Instance 1' },
      { account_key: 'inst-2', name: 'Instance 2' },
    ]);
    harness.detectChanges();
    await harness.fixture.whenStable();
    http.expectOne('/integrations/models/lab/instances/inst-1/collection').flush(status());
    http.expectOne('/integrations/models/lab/instances/inst-2/collection')
      .flush(status({ state: 'suspended', alerts: ['stale'], latest: null, last_success: null }));
    harness.detectChanges();
    await harness.fixture.whenStable();
    const text = harness.routeNativeElement!.textContent!;
    expect(text).toContain('États des collectes');
    expect(text).toContain('Instance 1');
    expect(text).toContain('Instance 2');
    expect(text).toContain('1 actif(s) · 0 suspendu(s)');
    expect(text).toContain('0 actif(s) · 1 suspendu(s)');
    expect(text).toContain('Réussi');
  });
});
