import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { DeploymentSearchPage } from './deployment-search-page';
import { IntegrationCatalogService } from './integration-catalog.service';
import { of } from 'rxjs';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('DeploymentSearchPage', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [DeploymentSearchPage],
      providers: [provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, provideRouter([]),
        { provide: IntegrationCatalogService, useValue: { list: () => of([]) } }],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('searches and displays the selected deployment with its requests and resources', async () => {
    const fixture = TestBed.createComponent(DeploymentSearchPage);
    http.expectOne('/inventory/vra/deployment/filter-options').flush({ tenant: 'tenant', instances: [], values: {} });
    http.expectOne('/inventory/vra/deployment/columns').flush({
      tenant: 'tenant', columns: [{ column_name: 'name', data_type: 'text' }], storage_mode: 'jsonb',
    });

    fixture.detectChanges();
    await fixture.whenStable();
    const input: HTMLInputElement = fixture.nativeElement.querySelector('input[name=name]');
    input.value = 'linux';
    input.dispatchEvent(new Event('input'));
    fixture.nativeElement.querySelector('form').dispatchEvent(new Event('submit'));
    const request = http.expectOne(req => req.url === '/inventory/vra/deployment/objects');
    expect(JSON.parse(request.request.params.get('filters')!)).toEqual([
      { field: 'name', type: 'contains', filter: 'linux' },
    ]);
    request.flush({ data: [{ id: 'dep-1', name: 'linux' }], total: 1 });
    fixture.detectChanges();
    const button: HTMLButtonElement = fixture.nativeElement.querySelector('.results button');
    button.click();
    http.expectOne('/inventory/vra/deployment/objects/dep-1/related').flush({
      data: { id: 'dep-1', name: 'linux', unknown: 'preserved' },
      relations: { requests: [{ id: 'req-1', name: 'Create' }], resources: [{ id: 'res-1', name: 'VM' }] },
    });
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('preserved');
    expect(fixture.nativeElement.textContent).toContain('req-1');
    expect(fixture.nativeElement.textContent).toContain('res-1');
  });

  it('loads related resources within the selected integration', async () => {
    const fixture = TestBed.createComponent(DeploymentSearchPage);
    http.expectOne('/inventory/vra/deployment/filter-options').flush({ tenant: 'tenant', instances: [], values: {} });
    http.expectOne('/inventory/vra/deployment/columns').flush({
      tenant: 'tenant', columns: [{ column_name: 'name', data_type: 'text' }], storage_mode: 'jsonb',
    });
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.nativeElement.querySelector('form').dispatchEvent(new Event('submit'));
    http.expectOne(req => req.url === '/inventory/vra/deployment/objects').flush({
      data: [{ id: 'same', name: 'deployment', instance_id: 'instance-a' }],
      total: 1,
    });
    fixture.detectChanges();
    fixture.nativeElement.querySelector('.results button').click();
    const related = http.expectOne(req => req.url === '/inventory/vra/deployment/objects/same/related');
    expect(related.request.params.get('instance')).toBe('instance-a');
    related.flush({
      data: { id: 'same', instance_id: 'instance-a' },
      relations: { resources: [] },
    });
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Les demandes ne sont pas collectées');
  });
});
