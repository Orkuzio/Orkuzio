import { BudgetService } from './budget.service';

describe('BudgetService', () => {
  const service = new BudgetService();
  const lines = [
    { id: '1', description: 'Fornitura', unitPriceCents: 10_000, quantity: 2, category: 'energia' as const },
    { id: '2', description: 'Verifica', unitPriceCents: 5_000, quantity: 1, category: 'manutenzione' as const },
  ];

  it('calcola il subtotale', () => {
    expect(service.subtotal(lines)).toBe(25_000);
  });

  it("aggiunge l'IVA al totale", () => {
    expect(service.computeTotal(lines)).toBe(30_500);
  });
});
