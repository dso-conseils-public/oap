import { JsonPipe, NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';

@Component({
  selector: 'app-json-form',
  imports: [JsonPipe, NgTemplateOutlet],
  template: `
    <ng-template #valueView let-value>
      @if (isObject(value)) {
        @if (entries(value).length === 0) {
          <p>Objet vide</p>
        } @else {
          <dl class="fields">
            @for (entry of entries(value); track entry[0]) {
              @if (!isComplex(entry[1])) {
                <div class="field"><dt>{{ entry[0] }}</dt><dd>{{ scalar(entry[1]) }}</dd></div>
              }
            }
          </dl>
          @for (entry of entries(value); track entry[0]) {
            @if (isComplex(entry[1])) {
              <details #section (toggle)="section.open">
                <summary>{{ entry[0] }} <span>{{ description(entry[1]) }}</span></summary>
                @if (section.open) {
                  <div class="nested">
                    <ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: entry[1] }" />
                  </div>
                }
              </details>
            }
          }
        }
      } @else if (isArray(value)) {
        @if (value.length === 0) {
          <p>Tableau vide</p>
        } @else {
          <ol class="items">
            @for (item of value; track $index) {
              <li>
                @if (isComplex(item)) {
                  <details #itemSection (toggle)="itemSection.open">
                    <summary>{{ itemTitle(item, $index) }} <span>{{ description(item) }}</span></summary>
                    @if (itemSection.open) {
                      <div class="nested">
                        <ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: item }" />
                      </div>
                    }
                  </details>
                } @else {
                  <span>{{ scalar(item) }}</span>
                }
              </li>
            }
          </ol>
        }
      } @else {
        <span>{{ scalar(value) }}</span>
      }
    </ng-template>
    <ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: data }" />
    <details #raw (toggle)="raw.open">
      <summary>Document JSON complet</summary>
      @if (raw.open) { <pre>{{ data | json }}</pre> }
    </details>
  `,
  styles: [`
    .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr)); gap: .75rem; margin: 0 0 1rem; }
    .field { min-width: 0; padding: .65rem; background: var(--oap-filter-surface); border-radius: 6px; }
    dt { color: var(--oap-muted); font-weight: 600; overflow-wrap: anywhere; }
    dd { margin: .25rem 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
    details { margin: .5rem 0; border: 1px solid var(--oap-border); border-radius: 6px; }
    summary { cursor: pointer; padding: .7rem; font-weight: 600; overflow-wrap: anywhere; }
    summary:focus-visible { outline: 2px solid var(--oap-accent); outline-offset: 2px; }
    summary span { color: var(--oap-muted); font-weight: 400; }
    .nested { padding: .5rem .75rem .75rem; }
    .items { margin: 0; padding-left: 1.5rem; }
    .items > li { padding: .15rem 0; overflow-wrap: anywhere; }
    pre { max-height: 60vh; overflow: auto; margin: 0; padding: .75rem; white-space: pre-wrap; overflow-wrap: anywhere; }
  `],
})
export class JsonForm {
  @Input({ required: true }) data!: Record<string, unknown>;

  protected isArray(value: unknown): value is unknown[] {
    return Array.isArray(value);
  }

  protected isObject(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
  }

  protected isComplex(value: unknown): boolean {
    return this.isArray(value) || this.isObject(value);
  }

  protected entries(value: Record<string, unknown>): [string, unknown][] {
    return Object.entries(value);
  }

  protected scalar(value: unknown): string {
    if (value === null) return 'null';
    if (value === '') return 'Chaîne vide';
    return String(value);
  }

  protected description(value: unknown): string {
    if (this.isArray(value)) return `Tableau · ${value.length} élément(s)`;
    return 'Objet';
  }

  protected itemTitle(value: unknown, index: number): string {
    if (this.isObject(value)) {
      for (const key of ['name', 'id']) {
        if (typeof value[key] === 'string' && value[key]) return `${index + 1}. ${value[key]}`;
      }
    }
    return `Élément ${index + 1}`;
  }
}
