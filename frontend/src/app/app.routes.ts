import { inject } from '@angular/core';
import { CanActivateFn, Router, Routes } from '@angular/router';
import { SessionService } from './session.service';

const adminGuard: CanActivateFn = async () => {
  const session = inject(SessionService);
  const router = inject(Router);
  session.ensureLoaded();
  await session.ready;
  return session.isAdmin() ? true : router.createUrlTree(['/']);
};

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'inventory/vra/deployment' },
  { path: 'search', title: 'OAP - Rechercher un déploiement', loadComponent: () => import('./deployment-search-page').then(page => page.DeploymentSearchPage) },
  { path: 'resources', pathMatch: 'full', redirectTo: 'inventory/vra/resource' },
  { path: 'object/:type', redirectTo: ({ params, queryParams }) => inject(Router).createUrlTree(
    ['/inventory', 'vra', params['type'], 'object'],
    { queryParams: { id: queryParams['id'], instance: queryParams['integration'] } },
  ) },
  { path: 'inventory/:modelId/:type/object', title: 'OAP - Détails', loadComponent: () => import('./inventory-object-page').then(page => page.InventoryObjectPage) },
  { path: 'inventory/:modelId/:type', title: 'OAP - Inventaire', loadComponent: () => import('./inventory-page').then(page => page.InventoryPage) },
  { path: 'admin/integrations', title: 'OAP - Intégrations', canActivate: [adminGuard], loadComponent: () => import('./integrations-page').then(page => page.IntegrationsPage) },
  { path: 'admin/integrations/alertes', title: 'OAP - Alertes de collecte', canActivate: [adminGuard], loadComponent: () => import('./collection-alerts-page').then(page => page.CollectionAlertsPage) },
  { path: 'admin/appels-sources', title: 'OAP - Appels vers les sources', canActivate: [adminGuard], loadComponent: () => import('./api-calls-page').then(page => page.ApiCallsPage) },
  { path: 'admin/integrations/:modelId/imports', title: 'OAP - Configuration des imports', canActivate: [adminGuard], loadComponent: () => import('./integration-imports-page').then(page => page.IntegrationImportsPage) },
  { path: 'admin/integrations/:modelId/collectes', title: 'OAP - États des collectes', canActivate: [adminGuard], loadComponent: () => import('./collection-status-page').then(page => page.CollectionStatusPage) },
  { path: 'admin/integrations/:modelId', title: 'OAP - Instances', canActivate: [adminGuard], loadComponent: () => import('./instance-admin-page').then(page => page.InstanceAdminPage) },
  { path: '**', redirectTo: '/' },
];
