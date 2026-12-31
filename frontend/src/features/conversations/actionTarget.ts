export const actionControls = ["assistance", "fiche_sales_record", "fiche_quotation", "fiche_project"] as const;
export type ActionControl = typeof actionControls[number];
export type ActionTarget = { control: ActionControl; recordId: string };

export const reasonLabels: Readonly<Record<string, string>> = {
  salesperson_review: "Intervention du conseiller",
  callback_requested: "Rappel demandé",
  quotation_requested: "Devis demandé",
  pricing_or_negotiation: "Prix ou négociation",
  financing_requested: "Financement demandé",
  resource_unavailable: "Ressource à trouver",
};

export function readActionTarget(search: string): ActionTarget | undefined {
  const params = new URLSearchParams(search);
  const control = actionControls.find((value) => value === params.get("action"));
  const recordId = params.get("record");
  if (control && recordId && recordId.length <= 150) return { control, recordId };
}
