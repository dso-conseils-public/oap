import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { IntegrationImportsPage } from './integration-imports-page';
import { InstanceImportsService } from './instance-imports.service';
import { IntegrationCatalogService } from './integration-catalog.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('IntegrationImportsPage', () => {
  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [IntegrationImportsPage],
      providers: [
        provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: IntegrationCatalogService, useValue: { list: () => of([]) } },
        { provide: InstanceImportsService, useValue: { instances: () => of([]), list: () => of([]) } },
        { provide: ActivatedRoute, useValue: { paramMap: of(convertToParamMap({ modelId: 'vra' })) } },
      ],
    });
  });

  it('shows the imports of the instances of the model and no shared configuration', () => {
    const fixture = TestBed.createComponent(IntegrationImportsPage);
    fixture.detectChanges();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('h1')?.textContent).toContain('Imports de l’intégration vra');
    expect(root.querySelector('a.back-link')?.getAttribute('href')).toBe('/admin/integrations/vra');
    expect(root.querySelector('app-instance-imports')).not.toBeNull();
    expect(root.querySelector('details.legacy')).toBeNull();
  });
});
