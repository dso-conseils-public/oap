import { TestBed } from '@angular/core/testing';
import { JsonForm } from './json-form';

describe('JsonForm', () => {
  it('navigates arbitrary nested objects and arrays without losing scalar values', () => {
    const fixture = TestBed.createComponent(JsonForm);
    fixture.componentRef.setInput('data', {
      name: '<img src=x>', enabled: false, count: 0, missing: null, empty: '',
      properties: { nested: { value: 'inside' }, emptyObject: {} },
      items: [{ name: 'first', flag: false }, [null, 0], 'text'],
      emptyArray: [],
    });
    fixture.detectChanges();
    const content = () => fixture.nativeElement.textContent as string;
    expect(content()).toContain('<img src=x>');
    expect(content()).toContain('false');
    expect(content()).toContain('0');
    expect(content()).toContain('null');
    expect(content()).toContain('Chaîne vide');
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
    expect(content()).not.toContain('inside');

    const open = (label: string) => {
      const summaries: HTMLElement[] = Array.from(fixture.nativeElement.querySelectorAll('summary'));
      const summary = summaries.find(item => item.textContent?.trim().startsWith(label))!;
      const details = summary.parentElement as HTMLDetailsElement;
      details.open = true;
      details.dispatchEvent(new Event('toggle'));
      fixture.detectChanges();
    };
    open('properties');
    open('nested');
    open('emptyObject');
    expect(content()).toContain('inside');
    expect(content()).toContain('Objet vide');
    open('items');
    expect(content()).toContain('1. first');
    expect(content()).toContain('text');
    open('1. first');
    expect(content()).toContain('flag');
    open('Élément 2');
    open('emptyArray');
    expect(content()).toContain('Tableau vide');
    open('Document JSON complet');
    expect(fixture.nativeElement.querySelector('pre').textContent).toContain('"properties"');
  });
});
