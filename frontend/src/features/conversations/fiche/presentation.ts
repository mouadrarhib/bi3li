import type { Evidence, FieldValue, Observation } from "./api";

export const fieldLabels: Record<string, string> = {
  first_name: "Prénom", last_name: "Nom", profile_name: "Nom WhatsApp", phone_number: "Téléphone WhatsApp",
  city: "Ville", profession: "Profession", company_name: "Entreprise", neighborhood: "Quartier",
  customer_type: "Type de client", preferred_language: "Langue préférée", preferred_contact_time: "Créneau préféré",
  current_vehicle: "Véhicule actuel", notes: "Notes", model: "Modèle", trim: "Version", brand: "Marque",
  quantity: "Quantité", intended_usage: "Usage prévu", color: "Couleur", desired_options: "Options souhaitées",
  is_competitor: "Modèle concurrent", interest_level: "Niveau d’intérêt", transmission: "Transmission",
  fuel_type: "Motorisation", payment_method: "Mode de paiement", budget_min: "Budget minimum",
  budget_max: "Budget maximum", down_payment: "Apport", monthly_payment: "Mensualité",
  financing_duration: "Durée du financement", financing_application_status: "Demande de financement",
  lender_decision: "Décision du prêteur", bank_relationship: "Banque déclarée",
  bank_account_activity: "Activité du compte", purchase_timeline: "Échéance d’achat",
  purchase_motivation: "Motif d’achat", decision_maker: "Décisionnaire", has_trade_in: "Reprise",
  eligibility_support: "Éléments d’éligibilité", financing_eligibility: "Avis d’éligibilité",
  sales_stage: "Étape commerciale", reported_sales_stage: "Étape déclarée",
  customer_reported_progress: "Avancement déclaré par le client",
  salesperson_reported_progress: "Avancement déclaré par le vendeur",
  next_action: "Prochaine action", follow_up_notes: "Notes de relance",
};

export const enumLabels: Record<string, Record<string, string>> = {
  customer_type: { individual: "Particulier", business: "Entreprise", other: "Autre" },
  transmission: { automatic: "Automatique", manual: "Manuelle", other: "Autre" },
  fuel_type: { diesel: "Diesel", petrol: "Essence", hybrid: "Hybride", plug_in_hybrid: "Hybride rechargeable", electric: "Électrique", other: "Autre" },
  interest_level: { low: "Faible", medium: "Moyen", high: "Élevé" },
  payment_method: { cash: "Comptant", financing: "Financement", leasing: "Location avec financement", other: "Autre" },
  sales_stage: { new: "Nouveau", qualified: "Qualifié", test_drive: "Essai", proposal: "Proposition", negotiation: "Négociation", won: "Gagné", lost: "Perdu" },
  financing_application_status: {
    not_submitted: "Non déposée", submitted: "Déposée", under_review: "En cours d’étude",
    withdrawn: "Retirée", approval_reported: "Accord déclaré par le client", decline_reported: "Refus déclaré par le client",
  },
  bank_account_activity: { active: "Actif", inactive: "Inactif", no_account: "Aucun compte" },
  lender_decision: { approved: "Accord", declined: "Refus", conditional: "Accord conditionnel" },
  financing_eligibility: { eligible: "Éligible", ineligible: "Non éligible", needs_review: "À examiner" },
};

export const eventLabels: Record<string, string> = {
  ready_to_purchase: "Prêt à acheter", deferred: "Achat reporté", within_7_days: "Sous 7 jours",
  within_30_days: "Sous 30 jours", within_90_days: "Sous 90 jours", over_90_days: "Au-delà de 90 jours",
  financing_approved: "Accord de financement déclaré", financing_blocked: "Financement bloqué",
  funds_available: "Fonds disponibles", financing_inquiry: "Question sur le financement", financing: "Financement",
  budget: "Budget", buying_signal: "Signal d’achat", objection: "Objection", requirement: "Besoin exprimé",
  insight: "Observation", general_inquiry: "Demande d’information", pricing_request: "Demande de prix",
  test_drive_request: "Demande d’essai", negotiation: "Négociation", no_longer_interested: "Intérêt retiré",
  engaged: "Intérêt exprimé", showroom_visit_request: "Visite en concession",
  financing_discussion_request: "Échange sur le financement", vehicle_comparison: "Comparaison de véhicules",
  vehicle_preference: "Préférence de véhicule", appointment_proposed: "Rendez-vous proposé",
  agreed_appointment: "Rendez-vous convenu", call_requested: "Rappel demandé", call_refused: "Appel refusé",
  contact_directive: "Préférence de contact", action_requested: "Action demandée",
  salesperson_commitment: "Engagement du vendeur", missing_information: "Information manquante",
  unanswered_question: "Question sans réponse",
};

export const actions: Record<string, string> = {
  call: "Appel", message: "Message", email: "Courriel", meeting: "Rendez-vous", test_drive: "Essai",
  quotation: "Devis", showroom_visit: "Visite en concession", financing_discussion: "Financement",
  other: "Autre", all: "Tous les canaux",
};
export const moneyFields = new Set(["budget_min", "budget_max", "down_payment", "monthly_payment"]);
export const integerFields = new Set(["quantity", "financing_duration"]);
export const textAreas = new Set([
  "notes", "desired_options", "intended_usage", "purchase_motivation", "eligibility_support", "follow_up_notes",
]);
export const isCalendarDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value);
const dateTime = new Intl.DateTimeFormat("fr-FR", { dateStyle: "medium", timeStyle: "short" });
const calendarDate = new Intl.DateTimeFormat("fr-FR", { dateStyle: "medium", timeZone: "UTC" });
const number = new Intl.NumberFormat("fr-FR");
const money = new Intl.NumberFormat("fr-FR", { style: "currency", currency: "MAD", maximumFractionDigits: 2 });

export function displayDate(value: string) {
  const instant = new Date(value);
  return Number.isFinite(instant.getTime()) ? dateTime.format(instant) : value;
}

export function fieldText(field: string, value: FieldValue | null, currency: "MAD" | null = null) {
  if (value === null) return "Non renseigné";
  if (Array.isArray(value)) return value.join(" · ");
  if (typeof value === "boolean") return value ? "Oui" : "Non";
  if ((currency || moneyFields.has(field)) && !Number.isNaN(Number(value))) {
    return money.format(Number(value));
  }
  if (enumLabels[field]) return enumLabels[field][String(value)] ?? "Autre valeur";
  if (field === "reported_sales_stage") return enumLabels.sales_stage[String(value)] ?? "Autre étape";
  if (field === "financing_duration" && typeof value === "number") return `${number.format(value)} mois`;
  if (field === "purchase_timeline" && typeof value === "string" && isCalendarDate(value)) {
    const parsed = new Date(value);
    if (Number.isFinite(parsed.getTime())) return calendarDate.format(parsed);
  }
  return typeof value === "number" ? number.format(value) : value;
}

export function speaker(evidence: Evidence) {
  return evidence.speaker === "customer" ? "Client" : "Vendeur";
}

export function statusText(item: Observation) {
  switch (item.status) {
    case "explicit": return item.evidence?.speaker === "salesperson" ? "Déclaré par le vendeur" : "Déclaré par le client";
    case "inferred": return "Inféré";
    case "manual_override": return "Saisie manuelle · verrouillée";
    case "historical": return "Historique";
    case "disputed": return "Information contestée";
    case "provider_metadata": return "Identité WhatsApp";
    case "question": return "Question";
    case "planned": return "Prévu";
    case "unknown": return "";
  }
}

export function draftValue(field: string, draft: string): FieldValue {
  const text = draft.trim();
  if (!text) throw new Error("Saisissez une valeur ou choisissez Effacer.");
  if (moneyFields.has(field)) {
    const normalized = text.replaceAll(/\s/g, "").replace(",", ".");
    if (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,2})?$/.test(normalized)) {
      throw new Error("Saisissez un montant positif en dirhams, avec deux décimales au maximum.");
    }
    return normalized;
  }
  if (integerFields.has(field)) {
    if (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 2_147_483_647) {
      throw new Error("Saisissez un nombre entier strictement positif.");
    }
    return Number(text);
  }
  if (field === "has_trade_in" || field === "is_competitor") return text === "true";
  return field === "desired_options" ? text.split("\n").map((item) => item.trim()).filter(Boolean) : text;
}
