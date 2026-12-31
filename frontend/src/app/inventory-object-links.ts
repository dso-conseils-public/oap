import { LocationStrategy } from '@angular/common';
import { inject, Injectable } from '@angular/core';
import { Router } from '@angular/router';
import { InventoryTarget } from './inventory.service';

@Injectable({ providedIn: 'root' })
export class InventoryObjectLinks {
  private readonly router = inject(Router);
  private readonly location = inject(LocationStrategy);

  url(target: InventoryTarget, id: string, instance: unknown): string {
    const queryParams = { id, ...(typeof instance === 'string' && instance ? { instance } : {}) };
    const tree = this.router.createUrlTree(['/inventory', target.integration, target.type, 'object'], { queryParams });
    return this.location.prepareExternalUrl(this.router.serializeUrl(tree));
  }
}
