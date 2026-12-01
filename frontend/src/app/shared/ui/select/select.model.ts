/** Opção de `app-select` e `app-sort-control`. `label` já vem traduzido. */
export interface SelectOption {
  readonly value: string;
  readonly label: string;
  readonly disabled?: boolean;
  /** Dito à direita do rótulo, no `app-multi-select`: o que a opção abrange
   * agora (quantos MRs a regra casa, por exemplo). Também entra na busca. */
  readonly description?: string;
}
