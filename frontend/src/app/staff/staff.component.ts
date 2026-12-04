import { DecimalPipe } from '@angular/common';
import { Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { ApiError, ApiService, InspectionResult, StaffTicket, TicketDetail } from '../api.service';

const STAFF_NAME_KEY = 'stepup.staffName';

const STATUS_LABELS: Record<string, string> = {
  needs_staff: 'Needs staff',
  approved: 'Approved',
  rejected: 'Rejected',
  resolved_by_bot: 'Resolved by bot',
};

const RETURN_LABELS: Record<string, string> = {
  label_sent: 'Waiting for parcel',
  received: 'Received, refunded',
  declined: 'Received, declined',
  not_received: 'Not received',
};

function readStaffName(): string {
  try {
    return localStorage.getItem(STAFF_NAME_KEY) ?? '';
  } catch {
    return '';
  }
}

/** Staff review: read what the agent prepared, then approve, edit, or reject it. */
@Component({
  selector: 'app-staff',
  imports: [FormsModule, DecimalPipe],
  templateUrl: './staff.component.html',
  styleUrl: './staff.component.css',
})
export class StaffComponent implements OnInit {
  private readonly api = inject(ApiService);

  readonly filters = [
    { value: 'needs_staff', label: 'Needs staff' },
    { value: 'awaiting_return', label: 'Returns to inspect' },
    { value: '', label: 'All tickets' },
    { value: 'approved', label: 'Approved' },
    { value: 'rejected', label: 'Rejected' },
    { value: 'resolved_by_bot', label: 'Resolved by bot' },
  ];
  readonly status = signal('needs_staff');
  readonly tickets = signal<StaffTicket[]>([]);
  readonly selected = signal<TicketDetail | null>(null);
  readonly loading = signal(false);
  readonly saving = signal(false);
  readonly error = signal<string | null>(null);
  readonly rejecting = signal(false);
  staffName = readStaffName();
  reply = '';
  note = '';

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.loading.set(true);
    this.error.set(null);
    this.api.listTickets(this.status()).subscribe({
      next: (tickets) => {
        this.tickets.set(tickets);
        this.loading.set(false);
      },
      error: (err) => this.fail(err),
    });
  }

  setStatus(status: string): void {
    this.status.set(status);
    this.selected.set(null);
    this.load();
  }

  open(ticketNumber: string): void {
    this.error.set(null);
    this.api.getTicket(ticketNumber).subscribe({
      next: (ticket) => this.show(ticket),
      error: (err) => this.fail(err),
    });
  }

  approve(): void {
    const ticket = this.selected();
    if (!ticket || !this.canDecide()) {
      return;
    }
    this.saving.set(true);
    this.api.approveTicket(ticket.ticket_number, this.rememberName(), this.reply.trim()).subscribe({
      next: (updated) => this.decided(updated),
      error: (err) => this.fail(err),
    });
  }

  reject(): void {
    const ticket = this.selected();
    if (!ticket || !this.canDecide() || !this.note.trim()) {
      return;
    }
    this.saving.set(true);
    this.api.rejectTicket(ticket.ticket_number, this.rememberName(), this.note.trim(), this.reply.trim()).subscribe({
      next: (updated) => this.decided(updated),
      error: (err) => this.fail(err),
    });
  }

  /** The warehouse result for a returned parcel. Only "received, as described" pays a refund. */
  inspect(result: InspectionResult): void {
    const ticket = this.selected();
    const name = this.staffName.trim();
    if (!ticket || !name || this.saving() || (result === 'received_not_ok' && !this.note.trim())) {
      return;
    }
    this.saving.set(true);
    this.api.inspectReturn(ticket.ticket_number, this.rememberName(), result, this.note.trim()).subscribe({
      next: (updated) => this.decided(updated),
      error: (err) => this.fail(err),
    });
  }

  awaitingParcel(ticket: TicketDetail): boolean {
    return ticket.returns.some((r) => r.status === 'label_sent');
  }

  returnLabel(status: string | null): string {
    return status ? (RETURN_LABELS[status] ?? status) : '';
  }

  canDecide(): boolean {
    return !this.saving() && !!this.staffName.trim() && !!this.reply.trim();
  }

  isOpen(ticket: TicketDetail): boolean {
    return ticket.status === 'needs_staff';
  }

  label(status: string): string {
    return STATUS_LABELS[status] ?? status;
  }

  private show(ticket: TicketDetail): void {
    this.selected.set(ticket);
    this.reply = ticket.final_reply ?? ticket.draft_reply ?? '';
    this.note = '';
    this.rejecting.set(false);
  }

  private decided(ticket: TicketDetail): void {
    this.saving.set(false);
    this.show(ticket);
    this.load();
  }

  private rememberName(): string {
    const name = this.staffName.trim();
    try {
      localStorage.setItem(STAFF_NAME_KEY, name);
    } catch {
      /* ignore */
    }
    return name;
  }

  private fail(err: unknown): void {
    this.loading.set(false);
    this.saving.set(false);
    this.error.set(err instanceof ApiError ? err.message : 'Something went wrong. Please try again.');
  }
}
