import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { CollectionAlertsPage } from './collection-alerts-page';
import { IntegrationCatalogService } from './integration-catalog.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('Global collection alert configuration', () => {
  const defaults = {
    revision: 0, missed_occurrences: 2, never_collected: true, failed: true, partial: true,
    interrupted: true, stale: true, pending_children: true,
  };
  beforeEach(() => TestBed.configureTestingModule({
    imports: [CollectionAlertsPage],
    providers: [
      provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }, provideRouter([]),
      { provide: IntegrationCatalogService, useValue: { list: () => of([]) } },
    ],
  }));

  it('changes and saves the shared alert policy', async () => {
    const fixture = TestBed.createComponent(CollectionAlertsPage);
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/collection-alerts').flush(defaults);
    fixture.detectChanges();
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    root.querySelector<HTMLInputElement>('[name="failed"]')!.click();
    fixture.detectChanges();
    root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    const request = http.expectOne('/integrations/collection-alerts');
    expect(request.request.method).toBe('PUT');
    expect(request.request.body).toEqual({ ...defaults, failed: false });
    request.flush({ ...defaults, failed: false, revision: 1 });
    fixture.detectChanges();
    expect(root.textContent).toContain('Configuration globale enregistrée');
    http.verify();
  });
});
