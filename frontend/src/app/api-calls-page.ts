import { DatePipe } from '@angular/common';
import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { RouterLink } from '@angular/router';
import { ApiCallReport, ApiCallsService, ApiCallTotals } from './api-calls.service';
import { Layout } from './layout';

const HOUR = 3_600_000;
const numbers = new Intl.NumberFormat('fr-FR');

export interface TimelineBar {
  start: Date;
  calls: number;
  errors: number;
  height: number;
  errorHeight: number;
}

@Component({
  selector: 'app-api-calls-page',
  imports: [DatePipe, FormsModule, Layout, MatButtonModule, RouterLink],
  templateUrl: './api-calls-page.html',
  styleUrls: ['./instance-admin-page.scss', './api-calls-page.scss'],
})
export class ApiCallsPage {
  private readonly service = inject(ApiCallsService);
  private requests = 0;
  protected readonly periods = [
    { hours: 24, label: '24 h' }, { hours: 168, label: '7 jours' }, { hours: 720, label: '30 jours' },
  ];
  protected readonly hours = signal(24);
  protected readonly integration = signal('');
  protected readonly report = signal<ApiCallReport | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');

  protected readonly timeline = computed<TimelineBar[]>(() => {
    const report = this.report();
    if (!report) return [];
    const step = report.bucket === 'day' ? 24 * HOUR : HOUR;
    const first = new Date(report.since);
    if (report.bucket === 'day') first.setUTCHours(0, 0, 0, 0);
    const last = Date.parse(report.generated_at);
    const known = new Map(report.timeline.map(item => [Date.parse(item.start), item]));
    const buckets: { start: Date; calls: number; errors: number }[] = [];
    for (let time = first.getTime(); time <= last; time += step) {
      const item = known.get(time);
      buckets.push({ start: new Date(time), calls: item?.calls ?? 0, errors: item?.errors ?? 0 });
    }
    const max = Math.max(1, ...buckets.map(item => item.calls));
    return buckets.map(item => ({
      ...item, height: (item.calls / max) * 100, errorHeight: (item.errors / max) * 100,
    }));
  });

  protected readonly services = computed(() => {
    const totals = new Map<string, number>();
    for (const item of this.report()?.endpoints ?? []) {
      const name = `${item.integration || item.host} · ${item.service || '/'}`;
      totals.set(name, (totals.get(name) ?? 0) + item.calls);
    }
    const rows = [...totals].map(([name, calls]) => ({ name, calls })).sort((a, b) => b.calls - a.calls);
    const max = Math.max(1, ...rows.map(row => row.calls));
    return rows.map(row => ({ ...row, width: (row.calls / max) * 100 }));
  });

  protected readonly maxEndpointCalls = computed(() =>
    Math.max(1, ...(this.report()?.endpoints ?? []).map(item => item.calls)));

  constructor() { this.load(); }

  protected setPeriod(hours: number): void {
    this.hours.set(hours);
    this.load();
  }

  protected setIntegration(integration: string): void {
    this.integration.set(integration);
    this.load();
  }

  protected load(): void {
    const request = ++this.requests;
    this.loading.set(true);
    this.error.set('');
    this.service.report(this.hours(), this.integration()).subscribe({
      next: report => {
        if (request !== this.requests) return;
        this.report.set(report);
        this.loading.set(false);
      },
      error: () => {
        if (request !== this.requests) return;
        this.error.set('Impossible de charger les appels vers les sources.');
        this.loading.set(false);
      },
    });
  }

  protected number(value: number): string { return numbers.format(value); }

  protected average(item: ApiCallTotals): string {
    if (!item.calls) return '—';
    const milliseconds = Math.round(item.duration_ms / item.calls);
    return milliseconds < 1000 ? `${milliseconds} ms` : `${(milliseconds / 1000).toFixed(1)} s`;
  }

  protected bytes(value: number): string {
    if (value < 1024) return `${value} o`;
    if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} ko`;
    if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} Mo`;
    return `${(value / 1024 ** 3).toFixed(2)} Go`;
  }

  protected errorRate(item: ApiCallTotals): string {
    return item.calls ? `${((item.errors / item.calls) * 100).toFixed(1)} %` : '0 %';
  }

  protected statuses(statuses: Record<string, number>): { name: string; calls: number }[] {
    return Object.entries(statuses).map(([name, calls]) => ({ name, calls })).sort((a, b) => b.calls - a.calls);
  }
}
