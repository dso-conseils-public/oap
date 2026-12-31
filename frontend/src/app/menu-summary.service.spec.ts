import { Subject } from 'rxjs';

import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { NavigationEnd, Router } from '@angular/router';

import { MenuSummaryService } from './menu-summary.service';


const SUMMARY = {
  model_id: 'vra',
  object_types: [
    { object_type: 'deployment', name: 'Déploiements', custom: false, total: 20054,
      has_active_import: true, active_imports: 2, suspended_imports: 0 },
    { object_type: 'project', name: 'Projets', custom: false, total: 0,
      has_active_import: false, active_imports: 0, suspended_imports: 0 },
    { object_type: 'audit_tmp', name: 'AuditTmp', custom: true, total: 0,
      has_active_import: true, active_imports: 1, suspended_imports: 0 },
  ],
};


describe('MenuSummaryService', () => {
  let http: HttpTestingController;
  let service: MenuSummaryService;
  let events: Subject<unknown>;

  beforeEach(() => {
    events = new Subject();
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting(), { provide: Router, useValue: { events } }],
    });
    http = TestBed.inject(HttpTestingController);
    service = TestBed.inject(MenuSummaryService);
  });

  afterEach(() => http.verify());

  it('fetches and parses the summary, then exposes only the visible types', () => {
    service.track(['vra']);
    http.expectOne('/integrations/models/vra/menu-summary').flush(SUMMARY);
    expect(service.visibleTypes('vra').map(entry => entry.object_type)).toEqual(['deployment', 'audit_tmp']);
    expect(service.entry('vra', 'project')?.total).toBe(0);
    expect(service.version()).toBe(1);
    expect(service.error()).toBe('');
  });

  it('refetches on navigation and on explicit refresh (admin action)', () => {
    service.track(['vra']);
    http.expectOne('/integrations/models/vra/menu-summary').flush(SUMMARY);
    events.next(new NavigationEnd(1, '/app/', '/app/'));
    http.expectOne('/integrations/models/vra/menu-summary').flush(SUMMARY);
    service.refresh('vra');
    http.expectOne('/integrations/models/vra/menu-summary').flush(SUMMARY);
    expect(service.version()).toBe(3);
  });

  it('rejects an invalid payload without bumping the version', () => {
    service.track(['vra']);
    http.expectOne('/integrations/models/vra/menu-summary').flush({ model_id: 'vra', object_types: [{ object_type: 'x' }] });
    expect(service.error()).toContain('résumé');
    expect(service.version()).toBe(0);
    expect(service.visibleTypes('vra')).toEqual([]);
  });
});
