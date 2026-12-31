import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { ApiCallsPage } from './api-calls-page';
import { IntegrationCatalogService } from './integration-catalog.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('Outgoing source calls page', () => {
  const now = new Date();
  now.setUTCMinutes(0, 0, 0);
  const since = new Date(now.getTime() - 23 * 3_600_000);
  const totals = (calls: number, errors: number) => ({ calls, errors, duration_ms: calls * 100, response_bytes: calls * 2048 });
  const report = (hours: number, calls: number) => ({
    hours, since: since.toISOString(), bucket: 'hour', generated_at: now.toISOString(), total: totals(calls, 2),
    hosts: [{ host: 'vra.lab:443', instances: ['Lab'] }],
    integrations: ['vra/Lab'],
    endpoints: [
      { host: 'vra.lab:443', integration: 'vra/Lab', service: 'deployment', method: 'GET', endpoint: '/deployment/api/deployments',
        origin: 'collecte', ...totals(calls - 3, 2), statuses: { '2xx': calls - 5, '5xx': 2 } },
      { host: 'vra.lab:443', integration: 'vra/Lab', service: 'iaas', method: 'POST', endpoint: '/iaas/api/login',
        origin: 'collecte', ...totals(3, 0), statuses: { '2xx': 3 } },
    ],
    imports: [{ instance_id: 'lab', integration: 'vra/Lab', import_key: 'k', import_name: 'Déploiements',
      path: '/deployment/api/deployments', instance_name: 'Lab', ...totals(calls, 2) }],
    timeline: [{ start: now.toISOString(), calls, errors: 2 }],
  });

  beforeEach(() => TestBed.configureTestingModule({
    imports: [ApiCallsPage],
    providers: [
      provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, provideRouter([]),
      { provide: IntegrationCatalogService, useValue: { list: () => of([]) } },
    ],
  }));

  it('shows calls per request type and reloads for another period and source', async () => {
    const fixture = TestBed.createComponent(ApiCallsPage);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/api-calls?hours=24').flush(report(24, 25));
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const text = () => root.textContent?.replace(/\s+/g, ' ') ?? '';
    expect(text()).toContain('/deployment/api/deployments');
    expect(text()).toContain('5xx : 2');
    expect(text()).toContain('8.0 %');
    expect(root.querySelectorAll('.timeline .bar').length).toBe(24);
    expect(root.querySelector('option[value="vra/Lab"]')?.textContent).toContain('vra/Lab');

    [...root.querySelectorAll('button')].find(button => button.textContent?.includes('7 jours'))!.click();
    http.expectOne('/integrations/api-calls?hours=168').flush(report(168, 25));
    fixture.detectChanges();
    await fixture.whenStable();
    const select = root.querySelector('select')!;
    select.value = 'vra/Lab';
    select.dispatchEvent(new Event('change'));
    http.expectOne('/integrations/api-calls?hours=168&integration=vra/Lab')
      .flush({ ...report(168, 0), endpoints: [], imports: [], timeline: [] });
    fixture.detectChanges();
    expect(text()).toContain('Aucun appel enregistré');
    http.verify();
  });

  it('rejects an invalid report', async () => {
    const fixture = TestBed.createComponent(ApiCallsPage);
    TestBed.inject(HttpTestingController).expectOne('/integrations/api-calls?hours=24').flush({ total: {} });
    fixture.detectChanges();
    expect((fixture.nativeElement as HTMLElement).querySelector('[role="alert"]')?.textContent)
      .toContain('Impossible de charger');
  });
});
