import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { InventoryReferenceChoice, InventoryReferences, referenceTargets } from './inventory-references';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('InventoryReferences', () => {
  let http: HttpTestingController;
  let service: InventoryReferences;

  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, provideRouter([])] });
    http = TestBed.inject(HttpTestingController);
    service = TestBed.inject(InventoryReferences);
  });

  afterEach(() => http.verify());

  it('resolves resource references in the same instance and retains missing objects', () => {
    let result: InventoryReferenceChoice[] = [];
    service.resolve({ integration: 'lab', type: 'asset' }, [{ id: 'one', name: 'VM' }, { id: 'missing' }, { custom: true }], 'instance-a')
      .subscribe(value => result = value);
    const first = http.expectOne(req => req.url === '/inventory/lab/asset/objects/one');
    const missing = http.expectOne(req => req.url === '/inventory/lab/asset/objects/missing');
    expect(first.request.params.get('instance')).toBe('instance-a');
    expect(missing.request.params.get('instance')).toBe('instance-a');
    missing.flush({}, { status: 404, statusText: 'Not Found' });
    first.flush({ data: { id: 'one', instance_id: 'instance-a' } });
    expect(result.map(item => item.label)).toEqual(['VM', 'missing', 'Élément 3']);
    const url = new URL(result[0].href!, 'http://localhost');
    expect(url.pathname).toContain('/inventory/lab/asset/object');
    expect(url.searchParams.get('id')).toBe('one');
    expect(url.searchParams.get('instance')).toBe('instance-a');
    expect(result[1].href).toBeNull();
    expect(result[2].href).toBeNull();
    expect(result[2].value).toEqual({ custom: true });
  });

  it('resolves deployments but does not treat access errors as missing', () => {
    let failed = false;
    service.resolve({ integration: 'vra', type: 'deployment' }, { id: 'dep' }, 'instance-a').subscribe({
      error: () => failed = true,
    });
    const request = http.expectOne(req => req.url === '/inventory/vra/deployment/objects/dep');
    expect(request.request.params.get('instance')).toBe('instance-a');
    request.flush({}, { status: 403, statusText: 'Forbidden' });
    expect(failed).toBe(true);
  });

  it('derives forward and reverse references from the manifest, not from vRA type names', () => {
    const lab = inventoryModels[1];
    expect(referenceTargets(lab, lab.object_types[1]).get('members')).toEqual({ integration: 'lab', type: 'asset' });
    expect(referenceTargets(lab, lab.object_types[0]).get('group')).toEqual({ integration: 'lab', type: 'group' });
    expect(referenceTargets(lab, lab.object_types[0]).has('phase')).toBe(false);
    const ambiguous = { ...lab, object_types: [
      ...lab.object_types, { ...lab.object_types[1], id: 'other_group' },
    ] };
    expect(referenceTargets(ambiguous, lab.object_types[0]).has('group')).toBe(false);
  });
});
