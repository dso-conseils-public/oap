import { Component, DestroyRef, Input, computed, effect, inject, linkedSignal, signal } from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatToolbarModule } from '@angular/material/toolbar';
import { NavigationEnd, Router, RouterLink, RouterLinkActive } from '@angular/router';
import { filter, map } from 'rxjs';
import { IntegrationCatalogService, IntegrationModel } from './integration-catalog.service';
import { MenuObjectType, MenuSummaryService } from './menu-summary.service';
import { SessionService } from './session.service';

type Domain = { key: string; name: string; icon: string; prefixes: string[] };

// Domaines de la colonne de gauche, dans l'ordre d'affichage, d'après le 1er segment du chemin d'API.
const DOMAINS: Domain[] = [
  { key: 'deployment', name: 'Déploiements', icon: 'deploy', prefixes: ['deployment'] },
  { key: 'iaas', name: 'Infrastructure (IaaS)', icon: 'server', prefixes: ['iaas'] },
  { key: 'blueprint', name: 'Blueprints', icon: 'blueprint', prefixes: ['blueprint', 'properties'] },
  { key: 'catalog', name: 'Catalogue', icon: 'catalog', prefixes: ['catalog'] },
  { key: 'vco', name: 'Orchestrator (vRO)', icon: 'flow', prefixes: ['vco'] },
  { key: 'form', name: 'Formulaires', icon: 'form', prefixes: ['form-service'] },
  { key: 'events', name: 'Événements', icon: 'bolt', prefixes: ['event-broker'] },
  { key: 'policy', name: 'Politiques', icon: 'shield', prefixes: ['policy'] },
];
const OTHER: Domain = { key: '*', name: 'Autres', icon: 'other', prefixes: [] };

function domainOf(path: string | undefined): Domain {
  const segment = path?.split('/')[1] ?? '';
  if (!segment) return OTHER;
  return DOMAINS.find(domain => domain.prefixes.includes(segment))
    ?? { key: `/${segment}/`, name: segment, icon: 'other', prefixes: [segment] };
}

function domainRank(key: string) {
  const index = DOMAINS.findIndex(domain => domain.key === key);
  return index >= 0 ? index : key === OTHER.key ? DOMAINS.length + 1 : DOMAINS.length;
}

function menuGroups(model: IntegrationModel, entries: MenuObjectType[]) {
  type Entry = { id: string; name: string; tooltip: string };
  const groups = new Map<string, Domain & { tooltip: string; volume: number; entries: Entry[] }>();
  for (const entry of entries) {
    const paths = [...new Set((model.default_imports ?? []).filter(s => s.object_type === entry.object_type)
      .map(s => s.path.split('?')[0]))];
    const domain = domainOf(paths[0]);
    const group = groups.get(domain.key)
      ?? { ...domain, tooltip: domain.prefixes.map(prefix => `/${prefix}/…`).join('\n'), volume: 0, entries: [] };
    group.volume += entry.total;
    group.entries.push({
      id: entry.object_type, name: entry.name,
      tooltip: [...paths, `${entry.total} objet(s)`].join('\n'),
    });
    groups.set(domain.key, group);
  }
  const sorted = [...groups.values()]
    .sort((a, b) => domainRank(a.key) - domainRank(b.key) || a.name.localeCompare(b.name, 'fr'));
  for (const group of sorted) {
    group.entries.sort((a, b) => a.name.localeCompare(b.name, 'fr'));
    group.tooltip += `\n${group.volume} objet(s)`;
  }
  return { model, groups: sorted, count: entries.length };
}

function modelInUrl(url: string): string | null {
  return /^\/(?:inventory|admin\/integrations)\/([^/?#]+)/.exec(url)?.[1] ?? null;
}

const MENU_MODEL_KEY = 'oap.menu.integration';

function readSavedModelId(): string | null {
  try {
    return localStorage.getItem(MENU_MODEL_KEY);
  } catch {
    return null;
  }
}

@Component({
  selector: 'app-layout',
  imports: [MatButtonModule, MatToolbarModule, RouterLink, RouterLinkActive],
  templateUrl: './layout.html',
  styleUrl: './layout.scss',
  host: { '[attr.data-theme]': 'theme()' },
})
export class Layout {
  private readonly catalog = inject(IntegrationCatalogService);
  private readonly menuSummary = inject(MenuSummaryService);
  private readonly session = inject(SessionService);
  protected readonly isAdmin = this.session.isAdmin;
  protected readonly userLabel = computed(() => this.isAdmin() ? this.session.username() ?? 'admin' : 'Anonyme');
  private readonly destroyRef = inject(DestroyRef);
  @Input() tenant = 'OAP';
  protected readonly themeError = signal('');
  protected readonly theme = signal<'light' | 'dark'>('light');
  protected readonly menuOpen = signal(true);
  protected readonly menuError = signal('');
  private readonly models = signal<IntegrationModel[]>([]);
  protected readonly menus = computed(() => {
    this.menuSummary.version(); // dépendance : recalcule quand un résumé arrive
    return this.models()
      .filter(model => model.package_api != null && model.object_types.length > 0)
      .map(model => menuGroups(model, this.menuEntries(model)))
      .filter(menu => menu.count > 0);
  });

  /** Entrées visibles d'un modèle : le résumé s'il est chargé, sinon tous les types déclarés. */
  private menuEntries(model: IntegrationModel): MenuObjectType[] {
    if (!this.menuSummary.hasSummary(model.id)) {
      return model.object_types.map(type => ({
        object_type: type.id, name: type.name, custom: false, total: 0,
        has_active_import: false, active_imports: 0, suspended_imports: 0,
      }));
    }
    return this.menuSummary.visibleTypes(model.id);
  }
  protected readonly adminModels = computed(() => this.models().filter(model => model.instance_fields != null));
  protected readonly catalogError = signal('');
  protected readonly catalogLoading = signal(true);
  protected readonly hasDeploymentSearch = computed(() => this.menus().some(({ model, groups }) =>
    model.id === 'vra' && groups.some(group => group.entries.some(entry => entry.id === 'deployment'))));
  private readonly router = inject(Router);
  private readonly url = toSignal(this.router.events.pipe(
    filter(event => event instanceof NavigationEnd), map(() => this.router.url)), { initialValue: this.router.url });
  private readonly savedModelId = readSavedModelId();
  private storedModelId = this.savedModelId;
  // Suit l'intégration de la page courante ; le sélecteur la remplace jusqu'à la navigation suivante.
  private readonly chosenModelId = linkedSignal<string | null, string | null>({
    source: () => modelInUrl(this.url()),
    computation: (fromUrl, previous) => fromUrl ?? previous?.value ?? this.savedModelId,
  });
  protected readonly currentMenu = computed<ReturnType<typeof menuGroups> | null>(() => {
    const menus = this.menus();
    return menus.find(menu => menu.model.id === this.chosenModelId())
      ?? menus.find(menu => menu.model.id === this.savedModelId) ?? menus.at(0) ?? null;
  });
  protected readonly currentModelId = computed(() => this.currentMenu()?.model.id ?? null);

  constructor() {
    // La session est chargée une fois par App (app.ts) ; le layout ne lit que les signaux.
    this.restoreTheme();
    this.restoreMenu();
    this.loadCatalog();
    // Suit les résumés de menu des intégrations chargées (poll 60 s + navigation + actions admin).
    effect(() => {
      const ids = this.models().filter(model => model.package_api != null).map(model => model.id);
      if (ids.length) this.menuSummary.track(ids);
    });
    effect(() => {
      const id = this.currentModelId();
      if (!id || id === this.storedModelId) return;
      try {
        localStorage.setItem(MENU_MODEL_KEY, id);
        this.storedModelId = id;
      } catch {
        this.menuError.set('Impossible d’enregistrer l’intégration choisie dans le menu.');
      }
    });
  }

  protected pickModel(id: string): void {
    this.chosenModelId.set(id);
  }

  // Sous 800 px, le menu couvre la page : il se referme dès qu'on choisit une page.
  protected closeOnSmallScreen(event: Event): void {
    const small = typeof matchMedia === 'function' && matchMedia('(max-width: 800px)').matches;
    if (small && (event.target as Element | null)?.closest('a')) this.toggleMenu();
  }

  protected loadCatalog(): void {
    this.catalogError.set('');
    this.catalogLoading.set(true);
    this.catalog.list().pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: models => {
        this.models.set(models);
        this.catalogLoading.set(false);
      },
      error: () => {
        this.catalogError.set('Impossible de charger les menus d’inventaire.');
        this.catalogLoading.set(false);
      },
    });
  }

  private restoreMenu(): void {
    try {
      const saved = localStorage.getItem('oap.menu');
      if (saved === 'open' || saved === 'closed') this.menuOpen.set(saved === 'open');
      else if (saved !== null) this.menuError.set('Impossible de restaurer le menu enregistré.');
    } catch {
      this.menuError.set('Impossible de restaurer le menu enregistré.');
    }
  }

  protected toggleMenu(): void {
    const open = !this.menuOpen();
    this.menuOpen.set(open);
    try {
      localStorage.setItem('oap.menu', open ? 'open' : 'closed');
      this.menuError.set('');
    } catch {
      this.menuError.set('Impossible d’enregistrer l’état du menu.');
    }
  }

  private restoreTheme(): void {
    try {
      const saved = localStorage.getItem('oap.theme');
      if (saved === 'light' || saved === 'dark') {
        this.theme.set(saved);
      } else if (saved !== null) {
        this.themeError.set('Impossible de restaurer le thème enregistré dans ce navigateur.');
      }
    } catch {
      this.themeError.set('Impossible de restaurer le thème enregistré dans ce navigateur.');
    }
  }

  protected toggleTheme(): void {
    const theme = this.theme() === 'light' ? 'dark' : 'light';
    this.theme.set(theme);
    try {
      localStorage.setItem('oap.theme', theme);
      this.themeError.set('');
    } catch {
      this.themeError.set('Impossible d’enregistrer le thème dans ce navigateur.');
    }
  }
}
