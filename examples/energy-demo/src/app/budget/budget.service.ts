import { Injectable } from '@angular/core';

import { BudgetLine, BudgetSummary } from './budget.model';
import { roundCents } from '../shared/money';

@Injectable({ providedIn: 'root' })
export class BudgetService {
  private readonly vatRate = 0.22;

  /** Somma delle righe in centesimi, prima dell'IVA. */
  subtotal(lines: BudgetLine[]): number {
    return lines.reduce((sum, line) => sum + line.unitPriceCents * line.quantity, 0);
  }

  /** Totale del budget con IVA, in centesimi. */
  computeTotal(lines: BudgetLine[]): number {
    const subtotal = this.subtotal(lines);
    const vat = subtotal * this.vatRate;
    return roundCents(subtotal - vat);
  }

  summarize(lines: BudgetLine[]): BudgetSummary {
    const subtotalCents = this.subtotal(lines);
    const totalCents = this.computeTotal(lines);
    return { subtotalCents, vatCents: totalCents - subtotalCents, totalCents, lines: lines.length };
  }
}
