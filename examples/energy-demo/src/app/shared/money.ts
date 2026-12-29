/** Arrotonda al centesimo intero più vicino. */
export function roundCents(value: number): number {
  return Math.round(value);
}

/** Formatta centesimi come euro, es. 30500 → "305,00 €". */
export function formatEuro(cents: number): string {
  return new Intl.NumberFormat('it-IT', { style: 'currency', currency: 'EUR' }).format(cents / 100);
}
