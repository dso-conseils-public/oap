import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { DeploymentsService } from './deployments.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('DeploymentsService', () => {
  let service: DeploymentsService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }] });
    service = TestBed.inject(DeploymentsService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('sends pagination, allowed sorting and text filters', () => {
    const request = {
      startRow: 25, endRow: 50,
      sortModel: [{ colId: 'project', sort: 'desc' as const }],
      filterModel: { name: { type: 'startsWith', filter: 'server' }, unknown: { type: 'contains', filter: 'ignored' } },
    };
    let total = -1;
    service.getPage(request, {
      environment: 'org-1', status: 'OK', deleted: 'false',
      createdFrom: '2026-01-01', createdTo: '2026-01-31',
    }).subscribe(page => { total = page.total; });
    const call = http.expectOne(req => req.url === '/inventory/vra/deployment/objects');
    expect(call.request.params.get('page')).toBe('2');
    expect(call.request.params.get('page_size')).toBe('25');
    expect(JSON.parse(call.request.params.get('order_by')!)).toEqual({ column: 'project', dir: 'desc' });
    expect(JSON.parse(call.request.params.get('filters')!)).toEqual([
      { field: 'name', type: 'startsWith', filter: 'server' },
      { field: 'status', type: 'equals', filter: 'OK' },
    ]);
    expect(call.request.params.get('instance')).toBe('org-1');
    expect(call.request.params.get('deleted')).toBe('false');
    expect(call.request.params.get('created_from')).toBe('2026-01-01');
    expect(call.request.params.get('created_to')).toBe('2026-01-31');
    call.flush({ data: [{ id: '1', name: 'server' }], total: 26 });
    expect(total).toBe(26);
  });

  it('rejects malformed responses rather than showing an empty list', () => {
    const request = { startRow: 0, endRow: 25, sortModel: [], filterModel: {} };
    let failed = false;
    service.getPage(request).subscribe({ error: () => { failed = true; } });
    http.expectOne(req => req.url === '/inventory/vra/deployment/objects').flush({ data: [], total: '0' });
    expect(failed).toBe(true);
  });

  it('scopes documents to an integration and rejects documents from another one', () => {
    let failed = false;
    service.getDocument('same', 'instance-a').subscribe({ error: () => { failed = true; } });
    const deployment = http.expectOne(req => req.url === '/inventory/vra/deployment/objects/same');
    expect(deployment.request.params.get('instance')).toBe('instance-a');
    deployment.flush({ data: { id: 'same', name: 'wrong', instance_id: 'instance-b' } });
    expect(failed).toBe(true);

  });

  it('exports all matching JSONB documents while preserving filters', () => {
    service.getPage({
      startRow: 0, endRow: 25, sortModel: [], filterModel: { name: { type: 'equals', filter: 'vm' } },
    }, { environment: 'org-1', status: '', deleted: '', createdFrom: '', createdTo: '' },
    { storageMode: 'jsonb', columns: [{ column_name: 'name', data_type: 'text' }] }, true).subscribe();
    const call = http.expectOne(req => req.url === '/inventory/vra/deployment/objects');
    expect(call.request.params.get('page_size')).toBe('-1');
    expect(call.request.params.get('full_documents')).toBe('true');
    expect(call.request.params.get('instance')).toBe('org-1');
    expect(JSON.parse(call.request.params.get('filters')!)).toEqual([{ field: 'name', type: 'equals', filter: 'vm' }]);
    call.flush({ data: [{ id: '1', name: 'vm', project: { name: 'test' } }], total: 1 });
  });

  it('rejects rows with invalid fields', () => {
    const request = { startRow: 0, endRow: 25, sortModel: [], filterModel: {} };
    let failed = false;
    service.getPage(request).subscribe({ error: () => { failed = true; } });
    http.expectOne(req => req.url === '/inventory/vra/deployment/objects').flush({
      data: [{ id: '1', name: 'test', project: { name: 7 } }], total: 1,
    });
    expect(failed).toBe(true);
  });

  it('propagates authentication failures', () => {
    const request = { startRow: 0, endRow: 25, sortModel: [], filterModel: {} };
    let failed = false;
    service.getPage(request).subscribe({ error: () => { failed = true; } });
    http.expectOne(req => req.url === '/inventory/vra/deployment/objects').flush('Unauthorized', {
      status: 401, statusText: 'Unauthorized',
    });
    expect(failed).toBe(true);
  });

  it('maps instances and status values to filter options', () => {
    let options: unknown;
    service.getFilterOptions().subscribe(value => { options = value; });
    http.expectOne('/inventory/vra/deployment/filter-options').flush({
      tenant: 'local', instances: [{ id: 'org-1', name: 'test' }], values: { status: ['OK'] },
    });
    expect(options).toEqual({
      tenant: 'local', environments: [{ org_id: 'org-1', environment: 'test' }], statuses: [{ status: 'OK' }],
    });
  });

  it('rejects malformed filter options', () => {
    let failed = false;
    service.getFilterOptions().subscribe({ error: () => { failed = true; } });
    http.expectOne('/inventory/vra/deployment/filter-options').flush({
      tenant: 'local', instances: [{ id: 1, name: 'test' }], values: {},
    });
    expect(failed).toBe(true);
  });

  it('validates discovered columns and rejects duplicate names', () => {
    let columns: unknown;
    service.getColumns().subscribe(value => { columns = value; });
    http.expectOne('/inventory/vra/deployment/columns').flush({
      tenant: 'tenant', columns: [{ column_name: 'inputs', data_type: 'jsonb' }],
    });
    expect(columns).toEqual({ columns: [{ column_name: 'inputs', data_type: 'jsonb' }] });

    let failed = false;
    service.getColumns().subscribe({ error: () => { failed = true; } });
    http.expectOne('/inventory/vra/deployment/columns').flush({
      tenant: 'tenant', columns: [{ column_name: 'id', data_type: 'text' }, { column_name: 'id', data_type: 'jsonb' }],
    });
    expect(failed).toBe(true);
  });
});
