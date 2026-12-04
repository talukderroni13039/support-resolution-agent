import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import { API_BASE_URL } from '../api.service';
import { StaffComponent } from './staff.component';

const API = 'http://api.test/api/v1';
const ok = <T>(data: T) => ({ success: true, data, meta: {} });
const fail = (code: string, message: string) => ({ success: false, error: { code, message }, meta: {} });

const ROW = {
  ticket_number: 'T-0501',
  type: 'damaged_item',
  status: 'needs_staff',
  return_status: null,
  summary: 'Summit Hiker (size 7), order 1101: Sole torn on arrival.',
  customer: { id: 'cus_lina', name: 'Lina Haddad', email: 'lina@example.com' },
  order_number: '1101',
  proposed_action: { action: 'refund', amount: 220 },
  resolved_by: null,
  created_at: null,
  resolved_at: null,
};
const DETAIL = {
  ...ROW,
  draft_reply: 'Hi Lina, we approved a refund of $220.00.',
  final_reply: null,
  resolution_note: null,
  order: {
    order_number: '1101',
    status: 'delivered',
    delivered_at: null,
    days_since_delivery: 2,
    item: { product: 'Summit Hiker', size: '7', price_paid: 220, is_final_sale: false, return_status: 'none' },
  },
  conversation: [
    { id: 'm1', role: 'customer', content: 'My shoes arrived with a torn sole.', response_type: null, run_id: null, created_at: null },
  ],
  refunds: [],
  returns: [],
  events: [{ actor: 'bot', event: 'created', created_at: null }],
};
const APPROVED = {
  ...DETAIL,
  status: 'approved',
  resolved_by: 'Asha',
  final_reply: DETAIL.draft_reply,
  refunds: [{ amount: 220, approved_by: 'Asha' }],
  events: [...DETAIL.events, { actor: 'staff', event: 'refund_issued', created_at: null }],
};

describe('StaffComponent', () => {
  let fixture: ComponentFixture<StaffComponent>;
  let http: HttpTestingController;
  let element: HTMLElement;

  const query = <T extends HTMLElement>(testId: string) => element.querySelector<T>(`[data-testid="${testId}"]`);

  function start(tickets: unknown[] = [ROW]): void {
    fixture = TestBed.createComponent(StaffComponent);
    element = fixture.nativeElement;
    fixture.detectChanges();
    http.expectOne(`${API}/staff/tickets?status=needs_staff`).flush(ok({ tickets }));
    fixture.detectChanges();
  }

  function openTicket(): void {
    query<HTMLButtonElement>('ticket-row')!.click();
    http.expectOne(`${API}/staff/tickets/T-0501`).flush(ok(DETAIL));
    fixture.detectChanges();
  }

  beforeEach(async () => {
    localStorage.clear();
    await TestBed.configureTestingModule({
      imports: [StaffComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), { provide: API_BASE_URL, useValue: API }],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    localStorage.clear();
  });

  it('lists tickets that need staff', () => {
    start();
    const row = query('ticket-row')!;
    expect(row.textContent).toContain('T-0501');
    expect(row.textContent).toContain('Lina Haddad');
    expect(row.textContent).toContain('order 1101');
    expect(row.textContent).toContain('Needs staff');
  });

  it('shows an empty state when there are no tickets', () => {
    start([]);
    expect(query('staff-empty')?.textContent).toContain('No tickets here');
  });

  it('reloads when the status filter changes', () => {
    start();
    fixture.componentInstance.setStatus('approved');
    http.expectOne(`${API}/staff/tickets?status=approved`).flush(ok({ tickets: [] }));
    fixture.componentInstance.setStatus('');
    http.expectOne(`${API}/staff/tickets`).flush(ok({ tickets: [ROW] }));
    fixture.detectChanges();
    expect(query('ticket-row')).not.toBeNull();
  });

  it('opens a ticket with the summary, proposal, order facts, conversation, and draft reply', () => {
    start();
    openTicket();
    const detail = query('ticket-detail')!;
    expect(detail.textContent).toContain('Sole torn on arrival.');
    expect(query('proposal')?.textContent).toContain('$220.00');
    expect(detail.textContent).toContain('Summit Hiker, size 7');
    expect(detail.textContent).toContain('My shoes arrived with a torn sole.');
    expect(fixture.componentInstance.reply).toBe('Hi Lina, we approved a refund of $220.00.');
  });

  it('cannot approve without a staff name', () => {
    start();
    openTicket();
    expect(query<HTMLButtonElement>('approve')!.disabled).toBeTrue();
    fixture.componentInstance.approve();
    http.expectNone(`${API}/staff/tickets/T-0501/approve`);
  });

  it('approves with an edited reply and shows the resolution', () => {
    start();
    openTicket();
    fixture.componentInstance.staffName = 'Asha';
    fixture.componentInstance.reply = 'Refund approved. Thank you for the photos.';
    fixture.componentInstance.approve();

    const request = http.expectOne(`${API}/staff/tickets/T-0501/approve`);
    expect(request.request.body).toEqual({ staff_name: 'Asha', final_reply: 'Refund approved. Thank you for the photos.' });
    request.flush(ok(APPROVED));
    http.expectOne(`${API}/staff/tickets?status=needs_staff`).flush(ok({ tickets: [] }));
    fixture.detectChanges();

    expect(query('resolution')?.textContent).toContain('Approved by Asha');
    expect(query('resolution')?.textContent).toContain('refund of $220.00 recorded');
    expect(query('approve')).toBeNull();
    expect(localStorage.getItem('stepup.staffName')).toBe('Asha');
  });

  it('rejects with a note and a reply', () => {
    start();
    openTicket();
    fixture.componentInstance.staffName = 'Asha';
    fixture.componentInstance.reply = "We can't approve this.";
    fixture.componentInstance.rejecting.set(true);
    fixture.componentInstance.reject();
    http.expectNone(`${API}/staff/tickets/T-0501/reject`); // a note is required

    fixture.componentInstance.note = 'Photos show wear.';
    fixture.componentInstance.reject();
    const request = http.expectOne(`${API}/staff/tickets/T-0501/reject`);
    expect(request.request.body).toEqual({ staff_name: 'Asha', note: 'Photos show wear.', final_reply: "We can't approve this." });
    request.flush(ok({ ...DETAIL, status: 'rejected', resolved_by: 'Asha', resolution_note: 'Photos show wear.', final_reply: "We can't approve this." }));
    http.expectOne(`${API}/staff/tickets?status=needs_staff`).flush(ok({ tickets: [] }));
    fixture.detectChanges();
    expect(query('resolution')?.textContent).toContain('Rejected by Asha');
    expect(query('ticket-detail')?.textContent).toContain('Photos show wear.');
  });

  describe('return inspection', () => {
    const RETURN_ROW = { ...ROW, ticket_number: 'T-0502', type: 'return', status: 'resolved_by_bot', return_status: 'label_sent', proposed_action: null };
    const RETURN_DETAIL = {
      ...DETAIL,
      ...RETURN_ROW,
      draft_reply: null,
      order: { ...DETAIL.order, item: { ...DETAIL.order.item, price_paid: 129, return_status: 'return_started' } },
      returns: [{ label_code: 'RL-1042-17', status: 'label_sent', reason: 'Changed my mind' }],
    };

    function openReturn(): void {
      start([RETURN_ROW]);
      query<HTMLButtonElement>('ticket-row')!.click();
      http.expectOne(`${API}/staff/tickets/T-0502`).flush(ok(RETURN_DETAIL));
      fixture.detectChanges();
    }

    it('shows a return waiting for its parcel, with no approve button', () => {
      openReturn();
      expect(query('ticket-row')?.textContent).toContain('Return: Waiting for parcel');
      expect(query('ticket-detail')?.textContent).toContain('RL-1042-17');
      expect(query('inspect-ok')?.textContent).toContain('refund $129.00');
      expect(query('approve')).toBeNull();
    });

    it('lists returns to inspect through the filter', () => {
      start();
      fixture.componentInstance.setStatus('awaiting_return');
      http.expectOne(`${API}/staff/tickets?status=awaiting_return`).flush(ok({ tickets: [RETURN_ROW] }));
      fixture.detectChanges();
      expect(query('ticket-row')?.textContent).toContain('T-0502');
    });

    it('records "received, as described" and shows the refund', () => {
      openReturn();
      fixture.componentInstance.staffName = 'Asha';
      fixture.componentInstance.inspect('received_ok');
      const request = http.expectOne(`${API}/staff/tickets/T-0502/inspect-return`);
      expect(request.request.body).toEqual({ staff_name: 'Asha', result: 'received_ok', note: null });
      request.flush(
        ok({
          ...RETURN_DETAIL,
          return_status: 'received',
          returns: [{ ...RETURN_DETAIL.returns[0], status: 'received' }],
          refunds: [{ amount: 129, approved_by: 'Asha' }],
          final_reply: 'A refund of $129.00 is on its way.',
        }),
      );
      http.expectOne(`${API}/staff/tickets?status=needs_staff`).flush(ok({ tickets: [] }));
      fixture.detectChanges();
      expect(query('return-result')?.textContent).toContain('Received, refunded');
      expect(query('return-result')?.textContent).toContain('refund of $129.00 recorded by Asha');
      expect(query('inspect-ok')).toBeNull();
    });

    it('needs a note to decline, and needs a name for any result', () => {
      openReturn();
      fixture.componentInstance.inspect('received_ok'); // no name yet
      fixture.componentInstance.staffName = 'Asha';
      fixture.componentInstance.inspect('received_not_ok'); // no note yet
      http.expectNone(`${API}/staff/tickets/T-0502/inspect-return`);

      fixture.componentInstance.note = 'Soles are scuffed.';
      fixture.componentInstance.inspect('received_not_ok');
      const request = http.expectOne(`${API}/staff/tickets/T-0502/inspect-return`);
      expect(request.request.body).toEqual({ staff_name: 'Asha', result: 'received_not_ok', note: 'Soles are scuffed.' });
      request.flush(
        ok({
          ...RETURN_DETAIL,
          return_status: 'declined',
          returns: [{ ...RETURN_DETAIL.returns[0], status: 'declined' }],
          resolution_note: 'Soles are scuffed.',
        }),
      );
      http.expectOne(`${API}/staff/tickets?status=needs_staff`).flush(ok({ tickets: [] }));
      fixture.detectChanges();
      expect(query('return-result')?.textContent).toContain('Received, declined');
      expect(query('ticket-detail')?.textContent).toContain('Soles are scuffed.');
    });
  });

  it('shows the error when a ticket was already resolved by someone else', () => {
    start();
    openTicket();
    fixture.componentInstance.staffName = 'Asha';
    fixture.componentInstance.approve();
    http
      .expectOne(`${API}/staff/tickets/T-0501/approve`)
      .flush(fail('TICKET_ALREADY_RESOLVED', 'Ticket T-0501 is already approved.'), { status: 409, statusText: 'Conflict' });
    fixture.detectChanges();
    expect(query('staff-error')?.textContent).toContain('already approved');
    expect(fixture.componentInstance.saving()).toBeFalse();
  });
});
