import { JsonPipe, NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';

@Component({
  selector: 'app-object-details',
  imports: [JsonPipe, NgTemplateOutlet],
  template: `
    <ng-template #valueView let-value>
      @if (isArray(value)) {
        @if (value.length) {
          <ol>
            @for (item of value; track $index) {
              <li><ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: item }" /></li>
            }
          </ol>
        } @else { <span>Tableau vide</span> }
      } @else if (isObject(value)) {
        @if (entries(value).length) {
          <dl>
            @for (entry of entries(value); track entry[0]) {
              <dt>{{ entry[0] }}</dt>
              <dd><ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: entry[1] }" /></dd>
            }
          </dl>
        } @else { <span>Objet vide</span> }
      } @else {
        <span>{{ scalar(value) }}</span>
      }
    </ng-template>
    <ng-container [ngTemplateOutlet]="valueView" [ngTemplateOutletContext]="{ $implicit: data }" />
    <details>
      <summary>Document JSON complet</summary>
      <pre>{{ data | json }}</pre>
    </details>
  `,
  styles: [`
    dl { display: grid; grid-template-columns: minmax(8rem, 1fr) minmax(0, 3fr); gap: .35rem 1rem; margin: .5rem 0; }
    dt { font-weight: 600; overflow-wrap: anywhere; }
    dd { min-width: 0; margin: 0; overflow-wrap: anywhere; }
    ol { margin: 0; padding-left: 1.5rem; }
    pre { overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
    summary { cursor: pointer; }
  `],
})
export class ObjectDetails {
  @Input({ required: true }) data!: Record<string, unknown>;

  protected isArray(value: unknown): value is unknown[] {
    return Array.isArray(value);
  }

  protected isObject(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
  }

  protected entries(value: Record<string, unknown>): [string, unknown][] {
    return Object.entries(value);
  }

  protected scalar(value: unknown): string {
    if (value === null) return 'null';
    if (value === '') return 'Chaîne vide';
    return String(value);
  }
}
