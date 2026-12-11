import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import { API_BASE_URL } from '../api.service';
import { ChatComponent } from './chat.component';

const API = 'http://api.test/api/v1';
const ok = <T>(data: T) => ({ success: true, data, meta: { request_id: 'req_1', processing_time_ms: 1 } });
const fail = (code: string, message: string) => ({ success: false, error: { code, message }, meta: {} });

const CUSTOMERS = [
  { id: 'cus_maya', name: 'Maya Patel', email: 'maya@example.com' },
  { id: 'cus_lina', name: 'Lina Haddad', email: 'lina@example.com' },
];
const USAGE = { llm_calls: 2, input_tokens: 5800, output_tokens: 180, cost_usd: 0.00067, latency_ms: 2300 };
const REPLY = {
  session_id: 'cnv_1',
  run_id: 'run_1',
  response_type: 'answer',
  outcome: 'answered',
  reply: 'Order **1088** is in transit.',
  pending_action: null,
  ticket: null,
  exit_reason: 'completed',
  usage: USAGE,
  trace: null,
};
const PENDING = { id: 'pa_1', tool: 'start_return', summary: 'Start a return for Trail Runner (size 8), order 1042', expires_at: null };
const CONFIRM_REPLY = {
  ...REPLY,
  run_id: 'run_2',
  response_type: 'confirm_request',
  outcome: 'confirmation_requested',
  reply: 'Order 1042 is inside the 30-day window. Shall I start the return?',
  pending_action: PENDING,
};
const RUN = {
  run_id: 'run_1',
  runner: 'framework',
  model: 'claude-haiku-5-5',
  status: 'completed',
  outcome: 'answered',
  exit_reason: 'completed',
  usage: USAGE,
  steps: [
    { step: 1, type: 'model_call', name: 'claude-haiku-5-5', input: null, output: { text: '' }, status: 'ok', error: null, latency_ms: 1200, input_tokens: 2800, output_tokens: 50, cost_usd: 0.0003 },
    { step: 2, type: 'tool_call', name: 'get_shipment_status', input: { order_number: '1088' }, output: { shipment_status: 'in_transit' }, status: 'ok', error: null, latency_ms: 20, input_tokens: null, output_tokens: null, cost_usd: null },
  ],
};

describe('ChatComponent', () => {
  let fixture: ComponentFixture<ChatComponent>;
  let http: HttpTestingController;
  let element: HTMLElement;

  const query = <T extends HTMLElement>(testId: string) => element.querySelector<T>(`[data-testid="${testId}"]`);
  const bubbles = () => Array.from(element.querySelectorAll('.message .bubble')).map((b) => b.textContent?.trim());

  /** Create the component and answer the customers request. */
  function start(customers = CUSTOMERS): void {
    fixture = TestBed.createComponent(ChatComponent);
    element = fixture.nativeElement;
    fixture.detectChanges();
    http.expectOne(`${API}/demo/customers`).flush(ok({ customers }));
    fixture.detectChanges();
  }

  async function type(text: string): Promise<void> {
    const input = query<HTMLTextAreaElement>('message-input')!;
    input.value = text;
    input.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
  }

  /** Put text in the composer and submit the form, as pressing Send does. */
  async function send(text: string): Promise<void> {
    fixture.componentInstance.draft = text;
    fixture.detectChanges();
    await fixture.whenStable();
    element.querySelector('form')!.dispatchEvent(new Event('submit'));
    fixture.detectChanges();
  }

  beforeEach(async () => {
    localStorage.clear();
    await TestBed.configureTestingModule({
      imports: [ChatComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), { provide: API_BASE_URL, useValue: API }],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    localStorage.clear();
  });

  it('loads the seeded customers and selects the first one', async () => {
    start();
    await fixture.whenStable();
    fixture.detectChanges();
    const options = Array.from(query<HTMLSelectElement>('customer-select')!.options).map((o) => o.textContent?.trim());
    expect(options).toEqual(['Maya Patel (maya@example.com)', 'Lina Haddad (lina@example.com)']);
    expect(fixture.componentInstance.customerId()).toBe('cus_maya');
    expect(query('empty-chat')).not.toBeNull();
  });

  it('sends a message: creates a session, shows the customer text, then the reply', async () => {
    start();
    await send('Where is my order 1088?');

    const session = http.expectOne(`${API}/chat/sessions`);
    expect(session.request.body).toEqual({ customer_id: 'cus_maya' });
    session.flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    fixture.detectChanges();

    const message = http.expectOne(`${API}/chat/messages`);
    expect(message.request.body).toEqual({
      session_id: 'cnv_1',
      message: 'Where is my order 1088?',
      include_trace: false,
      customer_id: CUSTOMERS[0].id,
    });
    expect(bubbles()).toEqual(['Where is my order 1088?', 'Looking that up…']);
    expect(query<HTMLButtonElement>('send')!.disabled).toBeTrue();

    message.flush(ok(REPLY));
    fixture.detectChanges();
    expect(bubbles()).toEqual(['Where is my order 1088?', 'Order 1088 is in transit.']);
    expect(element.querySelector('.bubble strong')?.textContent).toBe('1088');
    expect(element.querySelector('.meta')?.textContent).toContain('2 model calls');
    expect(localStorage.getItem('stepup.session.cus_maya')).toBe('cnv_1');
  });

  it('reuses the session for the next message', async () => {
    start();
    await send('first');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(REPLY));
    fixture.detectChanges();

    await send('second');
    http.expectNone(`${API}/chat/sessions`);
    const message = http.expectOne(`${API}/chat/messages`);
    expect(message.request.body.session_id).toBe('cnv_1');
    message.flush(ok({ ...REPLY, run_id: 'run_2', reply: 'Second reply.' }));
    fixture.detectChanges();
    expect(bubbles().length).toBe(4);
  });

  it('restores the chat history for the remembered session', () => {
    localStorage.setItem('stepup.customer', 'cus_lina');
    localStorage.setItem('stepup.session.cus_lina', 'cnv_9');
    start();
    http.expectOne(`${API}/chat/sessions/cnv_9/messages`).flush(
      ok({
        session_id: 'cnv_9',
        customer: CUSTOMERS[1],
        pending_action: null,
        messages: [
          { id: 'm1', role: 'customer', content: 'My shoes arrived damaged', response_type: null, run_id: null, created_at: null },
          { id: 'm2', role: 'assistant', content: 'Which order is it?', response_type: 'clarification', run_id: 'run_7', created_at: null },
        ],
      }),
    );
    fixture.detectChanges();
    expect(fixture.componentInstance.customerId()).toBe('cus_lina');
    expect(bubbles()).toEqual(['My shoes arrived damaged', 'Which order is it?']);
    expect(element.querySelector('.tag')?.textContent).toContain('Needs a detail');
    expect(query('trace-button')).not.toBeNull();
  });

  it('starts fresh when the remembered session no longer exists', () => {
    localStorage.setItem('stepup.session.cus_maya', 'cnv_gone');
    start();
    http
      .expectOne(`${API}/chat/sessions/cnv_gone/messages`)
      .flush(fail('SESSION_NOT_FOUND', 'No chat session with that ID.'), { status: 404, statusText: 'Not Found' });
    fixture.detectChanges();
    expect(query('error')).toBeNull();
    expect(query('empty-chat')).not.toBeNull();
    expect(localStorage.getItem('stepup.session.cus_maya')).toBeNull();
  });

  it('opens and closes the step trace for a reply', async () => {
    start();
    await send('Where is my order 1088?');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(REPLY));
    fixture.detectChanges();

    query<HTMLButtonElement>('trace-button')!.click();
    http.expectOne(`${API}/runs/run_1`).flush(ok(RUN));
    fixture.detectChanges();

    const panel = query('trace-panel')!;
    expect(panel.textContent).toContain('run_1');
    expect(panel.textContent).toContain('framework');
    const names = Array.from(panel.querySelectorAll('.step code')).map((c) => c.textContent);
    expect(names).toEqual(['claude-haiku-5-5', 'get_shipment_status']);
    expect(panel.textContent).toContain('2800 in / 50 out');
    expect(panel.textContent).toContain('in_transit');

    query<HTMLButtonElement>('trace-button')!.click();
    fixture.detectChanges();
    expect(query('trace-panel')).toBeNull();
  });

  it('labels analysis and guard steps, and shows the intent, rewrite, retries, and reply check', async () => {
    start();
    await send('and for sale items?');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(REPLY));
    fixture.detectChanges();

    query<HTMLButtonElement>('trace-button')!.click();
    http.expectOne(`${API}/runs/run_1`).flush(
      ok({
        ...RUN,
        analysis: { status: 'ok', intent: 'policy_question', standalone_query: 'Can sale items be returned?' },
        validation: { passed: true, repaired: true, issues: [], latency_ms: 1 },
        steps: [
          { ...RUN.steps[0], step: 1, type: 'analysis', name: 'query_analysis' },
          { ...RUN.steps[1], step: 2, attempts: 2 },
          { ...RUN.steps[1], step: 3, type: 'guard', name: 'run_stopped', status: 'error', error: 'max_steps' },
        ],
      }),
    );
    fixture.detectChanges();

    const panel = query('trace-panel')!;
    const kinds = Array.from(panel.querySelectorAll('.step .kind')).map((k) => k.textContent);
    expect(kinds).toEqual(['Analysis', 'Tool', 'Guard']);
    expect(query('trace-intent')!.textContent).toContain('policy_question');
    expect(query('trace-rewrite')!.textContent).toContain('Can sale items be returned?');
    expect(query('trace-validation')!.textContent).toContain('passed after one repair');
    expect(panel.textContent).toContain('2 attempts');
    expect(panel.textContent).toContain('max_steps');
  });

  it('shows Confirm and Cancel for a pending action, and Confirm sends "yes"', async () => {
    start();
    await send('Return order 1042, unworn');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(CONFIRM_REPLY));
    fixture.detectChanges();

    expect(query('pending-action')?.textContent).toContain('Start a return for Trail Runner (size 8), order 1042');
    expect(element.querySelector('.tag')?.textContent).toContain('Needs your confirmation');

    query<HTMLButtonElement>('confirm')!.click();
    fixture.detectChanges();
    const confirm = http.expectOne(`${API}/chat/messages`);
    expect(confirm.request.body.message).toBe('yes');
    confirm.flush(
      ok({
        ...REPLY,
        run_id: null,
        response_type: 'ticket_created',
        outcome: 'ticket_created',
        reply: "Done. I've sent your return request to our team. Reference T-0501.",
        ticket: { ticket_number: 'T-0501', type: 'return', status: 'needs_staff' },
        usage: { ...USAGE, llm_calls: 0 },
      }),
    );
    fixture.detectChanges();

    expect(query('pending-action')).toBeNull();
    expect(bubbles().slice(-2)).toEqual(['yes', "Done. I've sent your return request to our team. Reference T-0501."]);
    const tags = Array.from(element.querySelectorAll('.tag')).map((t) => t.textContent?.trim());
    expect(tags).toContain('Ticket created');
    // A reply resolved in code has no run, so there is no trace to open for it.
    expect(element.querySelectorAll('[data-testid="trace-button"]').length).toBe(1);
  });

  it('Cancel sends "no" and clears the pending action', async () => {
    start();
    await send('Return order 1042, unworn');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(CONFIRM_REPLY));
    fixture.detectChanges();

    query<HTMLButtonElement>('cancel')!.click();
    const cancel = http.expectOne(`${API}/chat/messages`);
    expect(cancel.request.body.message).toBe('no');
    cancel.flush(ok({ ...REPLY, run_id: null, reply: "No problem, I haven't started the return." }));
    fixture.detectChanges();
    expect(query('pending-action')).toBeNull();
  });

  it('restores a pending action with the chat history', () => {
    localStorage.setItem('stepup.session.cus_maya', 'cnv_5');
    start();
    http.expectOne(`${API}/chat/sessions/cnv_5/messages`).flush(
      ok({ session_id: 'cnv_5', customer: CUSTOMERS[0], pending_action: PENDING, messages: [] }),
    );
    fixture.detectChanges();
    expect(query('pending-action')?.textContent).toContain('Start a return');
  });

  it('shows an error and keeps the draft when sending fails', async () => {
    start();
    await send('hello');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http
      .expectOne(`${API}/chat/messages`)
      .flush(fail('LLM_ERROR', 'The assistant could not reach the model. Please try again.'), {
        status: 502,
        statusText: 'Bad Gateway',
      });
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(query('error')?.textContent).toContain('could not reach the model');
    expect(bubbles()).toEqual([]);
    expect(fixture.componentInstance.draft).toBe('hello');
    expect(fixture.componentInstance.sending()).toBeFalse();
  });

  it('shows a clear error when the backend is down', () => {
    fixture = TestBed.createComponent(ChatComponent);
    element = fixture.nativeElement;
    fixture.detectChanges();
    http.expectOne(`${API}/demo/customers`).error(new ProgressEvent('error'), { status: 0 });
    fixture.detectChanges();
    expect(query('error')?.textContent).toContain('Cannot reach the backend');
  });

  it('does not send an empty message', async () => {
    start();
    await type('   ');
    expect(query<HTMLButtonElement>('send')!.disabled).toBeTrue();
    fixture.componentInstance.send();
    http.expectNone(`${API}/chat/sessions`);
  });

  it('switching customer clears the thread, and New chat forgets the session', async () => {
    start();
    await send('first');
    http.expectOne(`${API}/chat/sessions`).flush(ok({ session_id: 'cnv_1', customer: CUSTOMERS[0] }));
    http.expectOne(`${API}/chat/messages`).flush(ok(REPLY));
    fixture.detectChanges();

    fixture.componentInstance.selectCustomer('cus_lina');
    fixture.detectChanges();
    expect(bubbles()).toEqual([]);
    expect(localStorage.getItem('stepup.customer')).toBe('cus_lina');

    fixture.componentInstance.selectCustomer('cus_maya');
    http.expectOne(`${API}/chat/sessions/cnv_1/messages`).flush(
      ok({ session_id: 'cnv_1', customer: CUSTOMERS[0], pending_action: null, messages: [] }),
    );
    query<HTMLButtonElement>('new-chat')!.click();
    fixture.detectChanges();
    expect(fixture.componentInstance.sessionId()).toBeNull();
    expect(localStorage.getItem('stepup.session.cus_maya')).toBeNull();
  });
});
