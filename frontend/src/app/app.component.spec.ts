import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';

import { AppComponent } from './app.component';
import { routes } from './app.routes';
import { RichTextPipe } from './rich-text.pipe';

describe('AppComponent', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [AppComponent],
      providers: [provideRouter(routes), provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
  });

  it('shows the product name and the Chat and Staff tabs', () => {
    const fixture = TestBed.createComponent(AppComponent);
    fixture.detectChanges();
    const element = fixture.nativeElement as HTMLElement;
    expect(element.querySelector('h1')?.textContent).toContain('StepUp Shoes');
    const links = Array.from(element.querySelectorAll('nav a')).map((a) => a.textContent?.trim());
    expect(links).toEqual(['Chat', 'Staff']);
  });

  it('routes /staff to the Staff tab, which loads tickets', async () => {
    const harness = await RouterTestingHarness.create('/staff');
    const http = TestBed.inject(HttpTestingController);
    http.expectOne((request) => request.url.includes('/staff/tickets')).flush({ success: true, data: { tickets: [] } });
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('[data-testid="staff-empty"]')?.textContent).toContain(
      'No tickets here',
    );
  });
});

describe('RichTextPipe', () => {
  const pipe = new RichTextPipe();

  it('renders bold and leaves other text alone', () => {
    expect(pipe.transform('Order **1042** shipped')).toBe('Order <strong>1042</strong> shipped');
  });

  it('escapes markup in the reply', () => {
    expect(pipe.transform('<img src=x onerror=alert(1)> **ok**')).toBe(
      '&lt;img src=x onerror=alert(1)&gt; <strong>ok</strong>',
    );
  });

  it('handles empty values', () => {
    expect(pipe.transform(null)).toBe('');
  });
});
