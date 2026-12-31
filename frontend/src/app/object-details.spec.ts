import { TestBed } from '@angular/core/testing';
import { ObjectDetails } from './object-details';

describe('ObjectDetails', () => {
  it('displays nested unknown fields, arrays, false, zero and empty values without interpreting HTML', () => {
    const fixture = TestBed.createComponent(ObjectDetails);
    fixture.componentRef.setInput('data', {
      type: 'Custom.unknown', properties: { count: 0, enabled: false, extra: '<img src=x>', empty: '' },
      values: ['first', { nested: null }],
    });
    fixture.detectChanges();
    const content = fixture.nativeElement.textContent;
    expect(content).toContain('Custom.unknown');
    expect(content).toContain('count');
    expect(content).toContain('0');
    expect(content).toContain('false');
    expect(content).toContain('<img src=x>');
    expect(content).toContain('Chaîne vide');
    expect(content).toContain('first');
    expect(content).toContain('nested');
    expect(content).toContain('null');
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
    expect(fixture.nativeElement.querySelector('pre').textContent).toContain('"Custom.unknown"');
  });
});
