import { DecimalPipe, JsonPipe } from '@angular/common';
import { Component, ElementRef, OnInit, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { ApiError, ApiService, ChatMessage, Customer, PendingAction, RunTrace, Usage } from '../api.service';
import { RichTextPipe } from '../rich-text.pipe';

const MAX_MESSAGE_CHARS = 2000;
const CUSTOMER_KEY = 'stepup.customer';
const sessionKey = (customerId: string) => `stepup.session.${customerId}`;

const RESPONSE_LABELS: Record<string, string> = {
  answer: 'Answer',
  clarification: 'Needs a detail',
  confirm_request: 'Needs your confirmation',
  ticket_created: 'Ticket created',
  refusal: 'Out of scope',
  notice: 'Notice',
};

/** localStorage can be unavailable (private windows); the chat must still work without it. */
function readStored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string | null): void {
  try {
    if (value === null) {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, value);
    }
  } catch {
    /* ignore */
  }
}

@Component({
  selector: 'app-chat',
  imports: [FormsModule, DecimalPipe, JsonPipe, RichTextPipe],
  templateUrl: './chat.component.html',
  styleUrl: './chat.component.css',
})
export class ChatComponent implements OnInit {
  private readonly api = inject(ApiService);
  private readonly thread = viewChild<ElementRef<HTMLElement>>('thread');

  readonly maxChars = MAX_MESSAGE_CHARS;
  readonly customers = signal<Customer[]>([]);
  readonly customerId = signal<string>('');
  readonly sessionId = signal<string | null>(null);
  readonly messages = signal<ChatMessage[]>([]);
  readonly usageByRun = signal<Record<string, Usage>>({});
  /** A return the agent prepared and is holding until the customer says yes or no. */
  readonly pending = signal<PendingAction | null>(null);
  readonly loading = signal(false);
  readonly sending = signal(false);
  readonly error = signal<string | null>(null);
  readonly trace = signal<RunTrace | null>(null);
  readonly traceLoading = signal<string | null>(null);
  draft = '';

  ngOnInit(): void {
    this.loading.set(true);
    this.api.listCustomers().subscribe({
      next: (customers) => {
        this.customers.set(customers);
        this.loading.set(false);
        if (customers.length === 0) {
          this.error.set('No demo customers found. Seed the database: uv run python scripts/seed_data.py');
          return;
        }
        const remembered = readStored(CUSTOMER_KEY);
        const chosen = customers.find((c) => c.id === remembered) ?? customers[0];
        this.selectCustomer(chosen.id);
      },
      error: (err) => this.fail(err),
    });
  }

  /** Switch the "signed in as" customer and restore their last chat if one exists. */
  selectCustomer(customerId: string): void {
    this.customerId.set(customerId);
    writeStored(CUSTOMER_KEY, customerId);
    this.resetView();
    const stored = readStored(sessionKey(customerId));
    if (!stored) {
      return;
    }
    this.loading.set(true);
    this.api.getMessages(stored).subscribe({
      next: (session) => {
        this.loading.set(false);
        if (session.customer.id !== customerId) {
          writeStored(sessionKey(customerId), null);
          return;
        }
        this.sessionId.set(session.session_id);
        this.messages.set(session.messages);
        this.pending.set(session.pending_action);
        this.scrollToEnd();
      },
      error: (err) => {
        this.loading.set(false);
        if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
          writeStored(sessionKey(customerId), null); // the data was reset; start fresh
        } else {
          this.fail(err);
        }
      },
    });
  }

  newChat(): void {
    writeStored(sessionKey(this.customerId()), null);
    this.resetView();
  }

  send(): void {
    this.submit(this.draft.trim());
  }

  /** The Confirm and Cancel buttons send the same words the customer could type. */
  answerPending(confirm: boolean): void {
    this.submit(confirm ? 'yes' : 'no');
  }

  private submit(text: string): void {
    if (!text || text.length > MAX_MESSAGE_CHARS || this.sending() || !this.customerId()) {
      return;
    }
    this.error.set(null);
    this.sending.set(true);
    const existing = this.sessionId();
    if (existing) {
      this.post(existing, text);
      return;
    }
    this.api.createSession(this.customerId()).subscribe({
      next: (session) => {
        this.sessionId.set(session.session_id);
        writeStored(sessionKey(this.customerId()), session.session_id);
        this.post(session.session_id, text);
      },
      error: (err) => this.fail(err),
    });
  }

  private post(sessionId: string, text: string): void {
    const pending: ChatMessage = {
      id: `local-${Date.now()}`,
      role: 'customer',
      content: text,
      response_type: null,
      run_id: null,
      created_at: null,
    };
    this.messages.update((list) => [...list, pending]);
    this.draft = '';
    this.scrollToEnd();
    this.api.sendMessage(sessionId, text, this.customerId()).subscribe({
      next: (reply) => {
        const runId = reply.run_id;
        if (runId) {
          this.usageByRun.update((map) => ({ ...map, [runId]: reply.usage }));
        }
        this.pending.set(reply.pending_action);
        this.messages.update((list) => [
          ...list,
          {
            id: `local-reply-${Date.now()}`,
            role: 'assistant',
            content: reply.reply,
            response_type: reply.response_type,
            run_id: reply.run_id,
            created_at: null,
          },
        ]);
        this.sending.set(false);
        this.scrollToEnd();
      },
      error: (err) => {
        // Keep what the customer typed so they can retry.
        this.messages.update((list) => list.filter((m) => m.id !== pending.id));
        this.draft = text;
        this.fail(err);
      },
    });
  }

  onEnter(event: Event): void {
    const keyEvent = event as KeyboardEvent;
    if (!keyEvent.shiftKey) {
      keyEvent.preventDefault();
      this.send();
    }
  }

  openTrace(runId: string): void {
    if (this.trace()?.run_id === runId) {
      this.trace.set(null);
      return;
    }
    this.traceLoading.set(runId);
    this.api.getRun(runId).subscribe({
      next: (run) => {
        this.trace.set(run);
        this.traceLoading.set(null);
      },
      error: (err) => {
        this.traceLoading.set(null);
        this.fail(err);
      },
    });
  }

  /** The label for a trace step: what kind of work it was. */
  stepKind(type: string): string {
    const labels: Record<string, string> = {
      model_call: 'Model',
      tool_call: 'Tool',
      guard: 'Guard',
      analysis: 'Analysis',
    };
    return labels[type] ?? type;
  }

  closeTrace(): void {
    this.trace.set(null);
  }

  label(responseType: string | null): string {
    return responseType ? (RESPONSE_LABELS[responseType] ?? responseType) : '';
  }

  private resetView(): void {
    this.sessionId.set(null);
    this.messages.set([]);
    this.usageByRun.set({});
    this.pending.set(null);
    this.trace.set(null);
    this.error.set(null);
    this.draft = '';
  }

  private fail(err: unknown): void {
    this.loading.set(false);
    this.sending.set(false);
    this.error.set(err instanceof ApiError ? err.message : 'Something went wrong. Please try again.');
  }

  private scrollToEnd(): void {
    setTimeout(() => {
      const element = this.thread()?.nativeElement;
      if (element) {
        element.scrollTop = element.scrollHeight;
      }
    });
  }
}
