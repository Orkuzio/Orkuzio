import { Injectable } from '@angular/core';

export interface MeterReading {
  meterId: string;
  readAt: string;
  kwh: number;
}

@Injectable({ providedIn: 'root' })
export class MeterService {
  /** Consumo tra la prima e l'ultima lettura, in kWh. */
  consumption(readings: MeterReading[]): number {
    if (readings.length < 2) return 0;
    const sorted = [...readings].sort((a, b) => a.readAt.localeCompare(b.readAt));
    return sorted[sorted.length - 1].kwh - sorted[0].kwh;
  }

  /** Costo stimato in centesimi a una tariffa in centesimi per kWh. */
  estimatedCostCents(readings: MeterReading[], tariffCentsPerKwh: number): number {
    return Math.round(this.consumption(readings) * tariffCentsPerKwh);
  }
}
