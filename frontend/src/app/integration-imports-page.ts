import { Component, inject } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { Layout } from './layout';
import { InstanceImports } from './instance-imports';

@Component({
  selector: 'app-integration-imports-page',
  imports: [InstanceImports, Layout, RouterLink],
  templateUrl: './integration-imports-page.html',
  styleUrl: './instance-admin-page.scss',
})
export class IntegrationImportsPage {
  protected modelId = '';

  constructor() {
    inject(ActivatedRoute).paramMap.pipe(takeUntilDestroyed()).subscribe(params => {
      this.modelId = params.get('modelId') ?? '';
    });
  }
}
