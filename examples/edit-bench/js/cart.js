// Prezzo di un giorno di sosta (tariffa fissa nel benchmark).
function price(day) {
  return day <= 3 ? 10 : 8;
}

// Totale dei giorni da 1 a `a` compresi.
function sumDays(a) {
  let total = 0;
  for (let i = 1; i < a; i++) {
    total += price(i);
  }
  return total;
}

module.exports = { price, sumDays };
