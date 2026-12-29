# Energy 3.0 — demo

A made-up project used to try the agent and for the tool benchmark (`backend/scripts/bench_tools.py`).

- `src/app/budget/` — Budget module: lines, subtotal, VAT, total
- `src/app/energy/` — meter readings and consumption
- `src/app/shared/` — utilities for amounts in cents

The tests run with `npm test` (Jest with ts-jest; `@angular/core` is replaced by a stub in `test/`, because the service uses
only `@Injectable`). They also work in the sandbox, where dependencies are installed once with the network and commands run
without it.

It contains a deliberate bug: `BudgetService.computeTotal` subtracts VAT instead of adding it, and the test
`budget.service.spec.ts` reports it. After a try, restore it with `git checkout examples/energy-demo`.
