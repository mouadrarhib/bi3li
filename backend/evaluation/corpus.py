from dataclasses import dataclass


@dataclass(frozen=True)
class Turn:
    text: str
    labels: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    speaker: str = "customer"
    voice: bool = False
    revises: int | None = None
    replies_to: int | None = None
    manual_city: str | None = None


# Labels describe new evidence, not facts already known to the fiche:
# s=signal, p=profile, o=opportunity, v=vehicle, d=directive, a=action.
# Checks specify expected persisted state after that turn.
def C(text, *labels, checks=(), voice=False, revises=None, replies_to=None, manual_city=None):
    return Turn(
        text,
        labels,
        checks,
        voice=voice,
        revises=revises,
        replies_to=replies_to,
        manual_city=manual_city,
    )


def S(text, *checks):
    return Turn(text, checks=checks, speaker="salesperson")


DEVELOPMENT = {
    "partner-corsa": (
        C(
            "Bonjour, pourriez-vous me préparer un devis écrit pour un Peugeot Partner ?",
            "v:Peugeot:Partner",
            "s:quotation_request",
            "a:quotation",
            checks=(
                "quote:Partner:open",
                "quote_owner:Partner:1:text",
                "evidence:vehicle:Partner:model:Partner:1:text",
            ),
        ),
        C(
            "Pouvez-vous m'appeler pour me renseigner sur l'Opel Corsa ?",
            "v:Opel:Corsa",
            "s:general_inquiry",
            "a:call",
            checks=(
                "quote:Partner:open",
                "vehicle:Corsa",
                "opportunities:1",
                "vehicles:2",
                "evidence:vehicle:Corsa:model:Corsa:2:text",
            ),
        ),
        C(
            "Finalement, merci de ne pas me téléphoner.",
            "d:call:false",
            checks=("consent:call:false", "!draft:call", "quote:Partner:open"),
        ),
        C("Entendu.", checks=("consent:call:false", "!draft:call", "quote:Partner:open")),
        C(
            "Vous pouvez me rappeler demain, s'il vous plaît.",
            "d:call:true",
            "a:call",
            checks=("consent:call:true", "quote:Partner:open", "draft:call"),
        ),
    ),
    "price-not-quote": (
        C(
            "Je regarde la Dacia Sandero.",
            "v:Dacia:Sandero",
            checks=("evidence:vehicle:Sandero:model:Sandero:1:text",),
        ),
        C(
            "Ch7al taman?",
            "s:pricing_request",
            checks=("signal:pricing_request:2", "!signal:quotation_request:2"),
        ),
    ),
    "info-ack": (
        C(
            "La Peugeot 208 est-elle disponible ?",
            "v:Peugeot:208",
            "s:general_inquiry",
            checks=("evidence:vehicle:208:model:208:1:text",),
        ),
        S("La 208 est disponible."),
        C("Ah", checks=("!signal:engaged:3", "!signal:ready_to_purchase:3")),
    ),
    "question-ack": (
        C(
            "Je cherche une Toyota Yaris.",
            "v:Toyota:Yaris",
            checks=("evidence:vehicle:Yaris:model:Yaris:1:text",),
        ),
        S("Vous confirmez le rendez-vous pour la Yaris ?"),
        C("Ah", replies_to=2, checks=("!signal:ready_to_purchase:3",)),
    ),
    "cash-centimes": (
        C(
            "Bghit Hyundai i20, budget maximum 16 million centimes marocains. Ghadi nkhless cash.",
            "v:Hyundai:i20",
            "o:budget_max:160000",
            "o:payment_method:cash",
            checks=(
                "plan:budget_max:160000",
                "plan:payment_method:cash",
                "evidence:plan:budget_max:160000:1:text",
                "evidence:plan:payment_method:cash:1:text",
            ),
        ),
    ),
    "ambiguous-currency": (
        C("Je veux une Kia Picanto.", "v:Kia:Picanto"),
        C(
            "Budget maximum 15000, ou 17000 euros selon la finition.",
            checks=(
                "!plan:budget_max:15000",
                "!plan:budget_max:17000",
                "plan:budget_max:null",
                "vehicle:Picanto:budget_max:null",
            ),
        ),
    ),
    "loan-question": (
        C(
            "واش كاين الكريدي على داسيا سانديرو؟",
            "s:financing_inquiry",
            checks=(
                "signal:financing_inquiry:1",
                "!signal:financing_blocked:1",
                "plan:payment_method:null",
                "opportunities:1",
                "vehicles:0",
            ),
        ),
    ),
    "loan-blocker": (
        C(
            "Je veux financer une Skoda Fabia, mais ma banque refuse le crédit.",
            "v:Skoda:Fabia",
            "o:payment_method:financing",
            "s:financing_blocked",
            checks=("signal:financing_blocked:1",),
        ),
        C(
            "La banque vient d'approuver mon financement.",
            "s:financing_approved",
            checks=("signal:financing_approved:2",),
        ),
    ),
    "city-correction": (
        C(
            "Ana saken f Rabat, kan9elleb 3la tomobil.",
            "p:city:Rabat",
            checks=("profile:city:Rabat",),
        ),
        C(
            "Correction : j'habite à Salé, plus à Rabat.",
            "p:city:Salé",
            checks=(
                "profile:city:Salé",
                "!conflict:city:Salé",
                "evidence:profile:city:Salé:2:text",
            ),
        ),
    ),
    "manual-value": (
        C("J'habite à Tanger.", "p:city:Tanger", checks=("profile:city:Tanger",)),
        C(
            "En fait je suis à Tétouan.",
            "p:city:Tétouan",
            manual_city="Tanger",
            checks=("profile:city:Tanger", "conflict:city:Tétouan"),
        ),
    ),
    "monthly-currency": (
        C(
            "Pour la Citroën C3, je choisis le crédit : 3000 DH par mois sur 48 mois.",
            "v:Citroën:C3",
            "o:payment_method:financing",
            "o:monthly_payment:3000",
            "o:financing_duration:48",
            checks=(
                "plan:monthly_payment:null",
                "plan:financing_duration:null",
                "evidence:vehicle:C3:monthly_payment:3000:1:text",
                "evidence:vehicle:C3:financing_duration:48:1:text",
                "evidence:vehicle:C3:payment_method:financing:1:text",
            ),
        ),
    ),
    "quote-delivered": (
        C(
            "Un devis Renault Clio svp.",
            "v:Renault:Clio",
            "s:quotation_request",
            "a:quotation",
            checks=("quote:Clio:open", "quote_owner:Clio:1:text"),
        ),
        S("Je vais envoyer le devis Clio demain.", "quote:Clio:open"),
        S(
            "Voici le devis de la Renault Clio.",
            "quote:Clio:fulfilled",
            "quote_resolution:Clio:3:text",
        ),
    ),
    "second-vehicle": (
        C(
            "Un devis pour la Toyota Yaris, s'il vous plaît.",
            "v:Toyota:Yaris",
            "s:quotation_request",
        ),
        C(
            "Je voudrais aussi un devis pour la Toyota Corolla.",
            "v:Toyota:Corolla",
            "s:quotation_request",
            checks=(
                "quote:Yaris:open",
                "quote:Corolla:open",
                "quote_owner:Yaris:1:text",
                "quote_owner:Corolla:2:text",
                "opportunities:1",
                "vehicles:2",
            ),
        ),
        C(
            "Annulez uniquement le devis Yaris.",
            checks=("quote:Yaris:withdrawn", "quote:Corolla:open", "quote_resolution:Yaris:3:text"),
        ),
    ),
    "separate-trims": (
        C(
            "Je regarde la Renault Clio en boîte automatique.",
            "v:Renault:Clio:transmission:automatic",
        ),
        C(
            "Et pour la Renault Express diesel ?",
            "v:Renault:Express:fuel_type:diesel",
            "s:general_inquiry",
            checks=(
                "vehicle:Clio:transmission:automatic",
                "vehicle:Express:fuel_type:diesel",
                "!vehicle:Clio:fuel_type:diesel",
                "evidence:vehicle:Clio:transmission:automatic:1:text",
                "evidence:vehicle:Express:fuel_type:diesel:2:text",
            ),
        ),
    ),
    "voice-revision": (
        C(
            "Envoyez-moi un devis pour la Renault Express.",
            "v:Renault:Express",
            "s:quotation_request",
            checks=("quote:Express:open",),
        ),
        C(
            "Annulez le devis Express.",
            voice=True,
            checks=("quote:Express:withdrawn", "quote_resolution:Express:2:voice_transcript"),
        ),
        C(
            "N'annulez pas le devis Express.",
            voice=True,
            revises=2,
            checks=("quote:Express:open", "!quote_resolution:Express:2:voice_transcript"),
        ),
    ),
    "transcript-language": (
        C(
            "Bghit devis 3la Kia Picanto 3afak.",
            "v:Kia:Picanto",
            "s:quotation_request",
            voice=True,
            checks=(
                "signal:quotation_request:1:voice_transcript",
                "quote_owner:Picanto:1:voice_transcript",
                "evidence:vehicle:Picanto:model:Picanto:1:voice_transcript",
            ),
        ),
    ),
    "seller-not-evidence": (
        S("Je vous propose une Nissan Micra. Son prix est de 155000 DH."),
        C(
            "Merci",
            checks=(
                "!vehicle:Micra",
                "!plan:budget_max:155000",
                "!signal:ready_to_purchase:2",
                "vehicles:0",
                "opportunities:0",
            ),
        ),
    ),
    "trade-in-negative": (
        C(
            "Je cherche une Volkswagen Polo, sans reprise. Je garde ma voiture actuelle.",
            "v:Volkswagen:Polo",
            "o:has_trade_in:false",
            checks=("plan:has_trade_in:false", "evidence:plan:has_trade_in:false:1:text"),
        ),
    ),
    "arabic-consent": (
        C("اتصل بي من فضلك", "d:call:true", "a:call", checks=("draft:call", "consent:call:true")),
        C("ما تعيطش ليا", "d:call:false", checks=("consent:call:false", "!draft:call")),
        C("شكرا", checks=("consent:call:false", "!draft:call", "!signal:engaged:3")),
    ),
    "deferred-vs-ready": (
        C(
            "Kantfker f Renault Captur, mais khalliha daba, ma ghadi nchri daba.",
            "v:Renault:Captur",
            "s:deferred",
            checks=(
                "signal:deferred:1",
                "!signal:ready_to_purchase:1",
                "evidence:vehicle:Captur:model:Captur:1:text",
            ),
        ),
    ),
}
