import { Component } from '@angular/core';

/** Week 1 placeholder. Tickets, proposals, and approve / reject arrive with the Week 2 harness. */
@Component({
  selector: 'app-staff',
  template: `
    <section class="empty" data-testid="staff-empty">
      <h2>No tickets yet</h2>
      <p>
        Tickets arrive in Week 2. Once the agent can start returns and request refunds, anything that needs a
        staff decision will appear here with a summary, a proposed action, and a draft reply.
      </p>
    </section>
  `,
  styles: `
    .empty {
      max-width: 520px;
      margin: 10vh auto 0;
      padding: 32px;
      text-align: center;
      background: var(--surface);
      border: 1px dashed var(--border);
      border-radius: 12px;
      color: var(--muted);
    }

    h2 {
      margin: 0 0 8px;
      color: var(--text);
    }

    p {
      margin: 0;
      line-height: 1.5;
    }
  `,
})
export class StaffComponent {}
