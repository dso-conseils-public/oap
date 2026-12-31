import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap } from '@angular/router';
import { LoginPage } from './login-page';

describe('Angular authentication pages', () => {
  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [LoginPage],
      providers: [
        provideHttpClient(), provideHttpClientTesting(),
        { provide: ActivatedRoute, useValue: { snapshot: {
          queryParamMap: convertToParamMap({ error: 'true', nextUrl: '/app/projects' }),
        } } },
      ],
    });
  });

  it('submits the existing login form with the requested return address', () => {
    const fixture = TestBed.createComponent(LoginPage);
    fixture.detectChanges();
    const form: HTMLFormElement = fixture.nativeElement.querySelector('form');
    expect(form.getAttribute('action')).toBe('/login');
    expect(form.querySelector<HTMLInputElement>('[name=nextUrl]')?.value).toBe('/app/projects');
    expect(form.querySelector<HTMLInputElement>('[name=password_input]')?.type).toBe('password');
    expect(fixture.nativeElement.textContent).toContain('Identifiant ou mot de passe incorrect');
  });

  it('toggles the password visibility without leaving the form', () => {
    const fixture = TestBed.createComponent(LoginPage);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    const input = root.querySelector<HTMLInputElement>('[name=password_input]')!;
    const toggle = root.querySelector<HTMLButtonElement>('.toggle-visibility')!;
    expect(toggle.getAttribute('aria-pressed')).toBe('false');
    toggle.click();
    fixture.detectChanges();
    expect(input.type).toBe('text');
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
    toggle.click();
    fixture.detectChanges();
    expect(input.type).toBe('password');
  });
});
