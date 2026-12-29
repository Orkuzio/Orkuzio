export interface BudgetLine {
  id: string;
  description: string;
  unitPriceCents: number;
  quantity: number;
  category: 'energia' | 'manutenzione' | 'servizi';
}

export interface BudgetSummary {
  subtotalCents: number;
  vatCents: number;
  totalCents: number;
  lines: number;
}
