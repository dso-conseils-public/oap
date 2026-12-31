import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { HttpErrorResponse } from '@angular/common/http';
import { friendlyApiError, InventoryResult, InventoryService } from './inventory.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('InventoryService', () => {
  let http: HttpTestingController;
  let service: InventoryService;
  const target = { integration: 'lab', type: 'asset' };
  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }] });
    http = TestBed.inject(HttpTestingController);
    service = TestBed.inject(InventoryService);
  });
  afterEach(() => http.verify());

  it('queries arbitrary scalar fields and accepts objects without vRA fields', () => {
    let result: InventoryResult | undefined;
    service.getPage(target, {
      startRow: 25, endRow: 50, sortModel: [{ colId: 'watts', sort: 'desc' }],
      filterModel: {
        watts: { type: 'equals', filter: '100' }, details: { type: 'contains', filter: 'ignored' },
        absent: { type: 'contains', filter: 'ignored' },
      },
    }, [{ column_name: 'watts', data_type: 'numeric' }, { column_name: 'details', data_type: 'jsonb' }])
      .subscribe(value => result = value);
    const request = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(request.request.params.get('page')).toBe('2');
    expect(JSON.parse(request.request.params.get('order_by')!)).toEqual({ column: 'watts', dir: 'desc' });
    expect(JSON.parse(request.request.params.get('filters')!)).toEqual([{ field: 'watts', type: 'equals', filter: '100' }]);
    request.flush({ data: [{ id: 'power-supply', watts: 100 }], total: 26 });
    expect(result).toEqual({ data: [{ id: 'power-supply', watts: 100 }], total: 26 });
  });

  it.each([
    { data: [], total: -1 }, { data: [], total: '0' }, { data: [{ watts: 1 }], total: 1 },
  ])('rejects an invalid result rather than returning an empty page: %j', payload => {
    let failed = false;
    service.getPage(target, { startRow: 0, endRow: 25, sortModel: [], filterModel: {} }, [])
      .subscribe({ error: () => failed = true });
    http.expectOne(req => req.url === '/inventory/lab/asset/objects').flush(payload);
    expect(failed).toBe(true);
  });

  it('rejects a document or related object from a different instance', () => {
    let failures = 0;
    service.getDocument(target, 'same / 1', 'a').subscribe({ error: () => failures++ });
    const document = http.expectOne(req => req.url === '/inventory/lab/asset/objects/same%20%2F%201');
    expect(document.request.params.get('instance')).toBe('a');
    document.flush({ data: { id: 'same / 1', instance_id: 'b' } });
    service.getRelated(target, 'same', 'a').subscribe({ error: () => failures++ });
    http.expectOne(req => req.url === '/inventory/lab/asset/objects/same/related').flush({
      data: { id: 'same', instance_id: 'a' },
      relations: { children: [{ id: 'child', instance_id: 'b' }] },
    });
    expect(failures).toBe(2);
  });
});

describe('friendlyApiError', () => {
  it('traduit les erreurs API connues et garde le fallback sinon', () => {
    const known = new HttpErrorResponse({ status: 400, error: { detail: 'Invalid filter column' } });
    expect(friendlyApiError(known, 'fallback')).toBe('Ce champ ne peut pas être filtré (objet ou champ non interrogeable).');
    const unknown = new HttpErrorResponse({ status: 400, error: { detail: 'Autre' } });
    expect(friendlyApiError(unknown, 'fallback')).toBe('fallback');
    expect(friendlyApiError(new Error('x'), 'fallback')).toBe('fallback');
  });
});
