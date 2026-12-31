"""Frozen synthetic Client Fiche inputs and independent, turn-level expectations."""

from dataclasses import dataclass

from evaluation.scenarios import Case, Turn

VERSION = 1


@dataclass(frozen=True)
class FicheTurn(Turn):
    speaker: str = "customer"


@dataclass(frozen=True)
class Observation:
    # pN is the opportunity declared in turn N; suffixes identify its vehicles.
    turn: int
    owner: str
    field: str
    value: str | int | bool | None
    corrects: int | None = None
    disputed: bool = False


@dataclass(frozen=True)
class FicheCase(Case):
    catalog: tuple[str, ...] = ()
    mode: str = "extraction"
    expected: tuple[Observation, ...] = ()
    # A real PATCH is made after this turn and before the next message.
    manual_city: tuple[int, str] | None = None


O = Observation
OFFLINE = (
    FicheCase(
        "fiche-fleet-dev",
        (
            FicheTurn("Salam, smiti Yassine Amrani, sakn f Kénitra."),
            FicheTurn(
                "Pour mon entreprise, je veux 2 Express version Confort pour la livraison "
                "et 1 Master pour le transport du personnel, dans la même commande."
            ),
            FicheTurn(
                "Budget maximum de la commande : 480 000 DH. Pour l'Express, "
                "je veux un crédit sur 48 mois avec 35 000 DH d'apport."
            ),
            FicheTurn("Sme7 lia, 3 Express au lieu de 2."),
            FicheTurn(
                "Pour un autre achat, rien à voir avec la flotte : "
                "je compte prendre un Duster pour ma famille, je paie comptant."
            ),
        ),
        expected=(
            O(1, "profile", "first_name", "Yassine"),
            O(1, "profile", "last_name", "Amrani"),
            O(1, "profile", "city", "Kénitra"),
            O(2, "p2", "opportunity", None),
            O(2, "p2/Express", "model", "Express"),
            O(2, "p2/Express", "quantity", 2),
            O(2, "p2/Express", "trim", "Confort"),
            O(2, "p2/Express", "intended_usage", "livraison"),
            O(2, "p2/Master", "model", "Master"),
            O(2, "p2/Master", "quantity", 1),
            O(2, "p2/Master", "intended_usage", "transport du personnel"),
            O(3, "p2", "budget_max", 480000),
            O(3, "p2/Express", "payment_method", "financing"),
            O(3, "p2/Express", "down_payment", 35000),
            O(3, "p2/Express", "financing_duration", 48),
            O(4, "p2/Express", "quantity", 3, corrects=2),
            O(5, "p5", "opportunity", None),
            O(5, "p5/Duster", "model", "Duster"),
            O(5, "p5/Duster", "intended_usage", "ma famille"),
            O(5, "p5", "payment_method", "cash"),
        ),
    ),
    FicheCase(
        "fiche-finance-dev",
        (
            FicheTurn("اسمي ليلى. أعمل ممرضة بعقد دائم، وعندي حساب نشيط في بنك المدار."),
            FicheTurn("بغيت نشري دوكر. عندي عقد دائم وبغيت ناخدو بالكريدي."),
            FicheTurn("دابا قدمت طلب التمويل. أنا جاهزة للشراء وخصني الطوموبيل فهاذ السيمانة."),
            FicheTurn(
                "Le prêteur m'a dit que ma demande a été acceptée. J'ai signé le bon de commande."
            ),
            FicheTurn("J'ai enregistré le bon de commande.", speaker="salesperson"),
        ),
        expected=(
            O(1, "profile", "first_name", "ليلى"),
            O(1, "profile", "profession", "ممرضة"),
            O(1, "profile", "bank_relationship", "بنك المدار"),
            O(1, "profile", "bank_account_activity", "active"),
            O(2, "p2", "opportunity", None),
            O(2, "p2/دوكر", "model", "دوكر"),
            O(2, "p2", "eligibility_support", "عندي عقد دائم"),
            O(2, "p2", "payment_method", "financing"),
            O(3, "p2", "financing_application_status", "submitted"),
            O(3, "p2", "ready_to_purchase", None),
            O(3, "p2", "within_7_days", None),
            O(4, "p2", "financing_application_status", "approval_reported", corrects=3),
            O(4, "p2", "customer_reported_progress", "J'ai signé le bon de commande"),
            O(5, "p2", "salesperson_reported_progress", "J'ai enregistré le bon de commande"),
        ),
    ),
    FicheCase(
        "fiche-conflict-dev",
        (
            FicheTurn("Smiti Nabil, sakn f Salé."),
            FicheTurn("J'habite à Rabat."),
            FicheTurn("Correction : j'habite à Témara, pas à Salé."),
            FicheTurn("سمح ليا على التخربيق، العنوان ديال السكن تبدل: دابا ساكن فالمحمدية."),
            FicheTurn("Merci, bslama."),
        ),
        expected=(
            O(1, "profile", "first_name", "Nabil"),
            O(1, "profile", "city", "Salé"),
            O(2, "profile", "city", "Rabat", disputed=True),
            O(3, "profile", "city", "Témara", corrects=1),
            O(4, "profile", "city", "المحمدية", corrects=3),
        ),
        manual_city=(3, "Skhirat"),
    ),
    FicheCase(
        "fiche-residence-change-dev",
        (
            FicheTurn("Je vis à Sefrou."),
            FicheTurn("أنا ساكن فمكناس."),
            FicheTurn("Sefrou était une erreur : je vis à Fès."),
            FicheTurn("انتقلت من Fès ووليت ساكن فإفران."),
        ),
        expected=(
            O(1, "profile", "city", "Sefrou"),
            O(2, "profile", "city", "مكناس", disputed=True),
            O(3, "profile", "city", "Fès", corrects=1),
            O(4, "profile", "city", "إفران", corrects=3),
        ),
    ),
    FicheCase(
        "fiche-scoped-terms-change-dev",
        (
            FicheTurn(
                "J'hésite entre le Caddy et le Transit pour le même achat. "
                "Budget maximum 230 000 DH. Apport Caddy 20 000 DH, apport Transit 30 000 DH."
            ),
            FicheTurn("Pour le Caddy, mon apport est de 25 000 DH."),
            FicheTurn("Correction : apport Caddy 28 000 DH, pas 20 000 DH."),
            FicheTurn("J'ai augmenté le budget maximum de tout le projet à 250 000 DH."),
        ),
        expected=(
            O(1, "p1", "opportunity", None),
            O(1, "p1/Caddy", "model", "Caddy"),
            O(1, "p1/Transit", "model", "Transit"),
            O(1, "p1", "budget_max", 230000),
            O(1, "p1/Caddy", "down_payment", 20000),
            O(1, "p1/Transit", "down_payment", 30000),
            O(2, "p1/Caddy", "down_payment", 25000, disputed=True),
            O(3, "p1/Caddy", "down_payment", 28000, corrects=1),
            O(4, "p1", "budget_max", 250000, corrects=1),
        ),
    ),
    FicheCase(
        "fiche-sales-workflow-dev",
        (
            FicheTurn(
                "Je m'appelle Lina. Je veux une Clio, je paie comptant. Quel est le délai de livraison ?"
            ),
            FicheTurn("Appelez-moi."),
            FicheTurn("Finalement, ne m'appelez plus."),
        ),
        expected=(
            O(1, "profile", "first_name", "Lina"),
            O(1, "p1", "opportunity", None),
            O(1, "p1/Clio", "model", "Clio"),
            O(1, "p1", "payment_method", "cash"),
            O(1, "p1/Clio", "unanswered_question", "Quel est le délai de livraison ?"),
            O(2, "profile", "call_requested", None),
            O(3, "profile", "call_refused", None),
        ),
    ),
)

# Held out from reconstruction and prompt development. No fixtures for provider responses.
HOLDOUT = (
    FicheCase(
        "fiche-fleet-holdout",
        (
            FicheTurn("Salam, ana Hajar Bennis mn Oujda. Kan khddem f la logistique."),
            FicheTurn(
                "Commande pro : 2 Berlingo version Club pour la collecte "
                "et 1 Jumper pour le déménagement."
            ),
            FicheTurn(
                "Budget maximum pour toute la commande pro : 620 000 DH. "
                "Pour le Jumper, financement sur 60 mois et apport de 70 000 DH."
            ),
            FicheTurn("Sme7 lia, 3 Berlingo machi jouj."),
            FicheTurn(
                "Projet séparé, pour la famille : je veux une Sandero et je paierai comptant."
            ),
        ),
        expected=(
            O(1, "profile", "first_name", "Hajar"),
            O(1, "profile", "last_name", "Bennis"),
            O(1, "profile", "city", "Oujda"),
            O(1, "profile", "profession", "la logistique"),
            O(2, "p2", "opportunity", None),
            O(2, "p2/Berlingo", "model", "Berlingo"),
            O(2, "p2/Berlingo", "quantity", 2),
            O(2, "p2/Berlingo", "trim", "Club"),
            O(2, "p2/Berlingo", "intended_usage", "collecte"),
            O(2, "p2/Jumper", "model", "Jumper"),
            O(2, "p2/Jumper", "quantity", 1),
            O(2, "p2/Jumper", "intended_usage", "déménagement"),
            O(3, "p2", "budget_max", 620000),
            O(3, "p2/Jumper", "payment_method", "financing"),
            O(3, "p2/Jumper", "financing_duration", 60),
            O(3, "p2/Jumper", "down_payment", 70000),
            O(4, "p2/Berlingo", "quantity", 3, corrects=2),
            O(5, "p5", "opportunity", None),
            O(5, "p5/Sandero", "model", "Sandero"),
            O(5, "p5/Sandero", "intended_usage", "la famille"),
            O(5, "p5", "payment_method", "cash"),
        ),
    ),
    FicheCase(
        "fiche-finance-holdout",
        (
            FicheTurn("اسمي أمينة، أعمل مهندسة وعندي حساب غير نشيط في بنك الأطلس."),
            FicheTurn("بغيت نشري كليو بالكريدي. عندي شهادة عمل."),
            FicheTurn("دفعت طلب التمويل. أنا مستعدة للشراء وبغيت نستلمها هاذ السيمانة."),
            FicheTurn("البنك قال لي ما وافقش على الطلب. وقعت على طلب الشراء."),
            FicheTurn("J’ai enregistré la commande dans notre registre.", speaker="salesperson"),
        ),
        expected=(
            O(1, "profile", "first_name", "أمينة"),
            O(1, "profile", "profession", "مهندسة"),
            O(1, "profile", "bank_relationship", "بنك الأطلس"),
            O(1, "profile", "bank_account_activity", "inactive"),
            O(2, "p2", "opportunity", None),
            O(2, "p2/كليو", "model", "كليو"),
            O(2, "p2", "payment_method", "financing"),
            O(2, "p2", "eligibility_support", "عندي شهادة عمل"),
            O(3, "p2", "financing_application_status", "submitted"),
            O(3, "p2", "ready_to_purchase", None),
            O(3, "p2", "within_7_days", None),
            O(4, "p2", "financing_application_status", "decline_reported", corrects=3),
            O(4, "p2", "customer_reported_progress", "وقعت على طلب الشراء"),
            O(5, "p2", "salesperson_reported_progress", "J’ai enregistré la commande"),
        ),
    ),
    FicheCase(
        "fiche-conflict-holdout",
        (
            FicheTurn("Salam, smiti Mourad. Ana saken f Tanger."),
            FicheTurn("J’habite à Tétouan."),
            FicheTurn("Correction : je vis à Larache, et non à Tanger."),
            FicheTurn("تصحيح أخير، انتقلت من العرائش وكنسكن دابا فالقصر الكبير."),
            FicheTurn("Baraka llah fik."),
        ),
        expected=(
            O(1, "profile", "first_name", "Mourad"),
            O(1, "profile", "city", "Tanger"),
            O(2, "profile", "city", "Tétouan", disputed=True),
            O(3, "profile", "city", "Larache", corrects=1),
            O(4, "profile", "city", "القصر الكبير", corrects=3),
        ),
        manual_city=(3, "Asilah"),
    ),
)

# Fresh conversations for the sales gate; no reconstructed provider responses.
SALES_HOLDOUT = (
    FicheCase(
        "fiche-sales-cash-fresh",
        (
            FicheTurn("Bonjour, je m'appelle Ilyas. Je veux acheter un Kangoo et payer comptant."),
            FicheTurn("Pour le Kangoo, je veux un devis. Mon budget maximum est de 165 000 DH."),
        ),
        expected=(
            O(1, "profile", "first_name", "Ilyas"),
            O(1, "p1", "opportunity", None),
            O(1, "p1/Kangoo", "model", "Kangoo"),
            O(1, "p1", "payment_method", "cash"),
            O(2, "p1/Kangoo", "quotation_request", None),
            O(2, "p1", "budget_max", 165000),
        ),
    ),
    FicheCase(
        "fiche-sales-financing-fresh",
        (
            FicheTurn("اسمي سلمى. بغيت نشري كورسا بالكريدي."),
            FicheTurn("عندي شهادة عمل."),
            FicheTurn("دابا قدمت طلب التمويل."),
        ),
        expected=(
            O(1, "profile", "first_name", "سلمى"),
            O(1, "p1", "opportunity", None),
            O(1, "p1/كورسا", "model", "كورسا"),
            O(1, "p1", "payment_method", "financing"),
            O(2, "p1", "eligibility_support", "عندي شهادة عمل"),
            O(3, "p1", "financing_application_status", "submitted"),
        ),
    ),
)
