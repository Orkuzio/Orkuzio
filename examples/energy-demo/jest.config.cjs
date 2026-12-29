/** Test del progetto di prova con Jest + ts-jest: girano anche nella sandbox, senza Angular CLI.
 *  `@angular/core` è sostituito da uno stub: il servizio usa solo `@Injectable`. */
module.exports = {
  testEnvironment: "node",
  roots: ["<rootDir>/src"],
  transform: { "^.+\\.ts$": ["ts-jest", { tsconfig: "tsconfig.json", diagnostics: false }] },
  moduleNameMapper: { "^@angular/core$": "<rootDir>/test/angular-core.stub.ts" },
};
