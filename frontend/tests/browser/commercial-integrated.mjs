// Invoked by the opt-in Python test with an isolated server and synthetic session.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stdout } from "node:process";
import { URL } from "node:url";
import { chromium } from "playwright-core";

const fixture = JSON.parse(readFileSync(0, "utf8"));
assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(10_000);
  await page.context().addCookies([{
    name: fixture.cookieName, value: fixture.token, url: fixture.origin, httpOnly: true,
  }]);
  const external = [];
  await page.route("**/*", (route) => {
    if (new URL(route.request().url()).origin === fixture.origin) return route.continue();
    external.push(new URL(route.request().url()).origin);
    return route.abort();
  });
  const eventTypes = new Set();
  page.on("websocket", (socket) => {
    socket.on("framereceived", ({ payload }) => eventTypes.add(JSON.parse(String(payload)).type));
  });
  const api = async (path, options) => {
    const response = await page.request.fetch(`${fixture.origin}/api/v1${path}`, {
      ...options, headers: { Origin: fixture.origin },
    });
    assert.ok(response.ok(), `${path} returned ${response.status()}`);
    return response.status() === 204 ? undefined : response.json();
  };
  const conversation = (id) => `/conversations/${id}`;
  const dossier = (id) => api(`${conversation(id)}/fiche`);
  const summary = (query = "") => api(`/commercial/summary${query}`);
  const actions = (query = "") => api(`/commercial/actions${query}`);
  const notices = () => api("/notifications");
  const primary = () => page.getByRole("link", { name: "À traiter", exact: true });
  const activity = () => page.getByRole("link", { name: "Activité commerciale", exact: true });
  const count = (total) => page.getByRole("heading", { name: `File d’actions ${total} action${total === 1 ? "" : "s"}` }).waitFor();
  const stat = (name, total) => page.getByRole("button", { name: `${name} ${total}`, exact: true });
  const ficheDialog = page.getByRole("dialog", { name: "Dossier de conversation" });
  const alerts = page.getByRole("dialog", { name: "Notifications", exact: true });
  const back = page.getByRole("link", { name: "Retour au pilotage" });
  const closeFiche = () => ficheDialog.getByRole("button", { name: "Fermer le dossier" }).click();
  const closeAlerts = () => alerts.getByRole("button", { name: "Fermer les notifications" }).click();
  const filter = (name) => page.getByRole("combobox", { name, exact: true });
  const notice = (title) => alerts.locator(".notification-row").filter({ hasText: title });
  const editor = (name) => ficheDialog.getByRole("form", { name });

  async function compareFiches() {
    const ids = [fixture.first, fixture.second];
    const source = await Promise.all(ids.map(dossier));
    const threads = await Promise.all(ids.map((id) => api(conversation(id))));
    const report = await summary();
    const queue = await actions();
    const records = source.flatMap((fiche) => fiche.sales.records.map((record) => record.entry));
    const assistance = threads.filter((thread) => thread.assistance?.status === "active");
    const pending = (status) => status === "pending" || status === "scheduled";
    const workflow = records.filter((entry) => entry.kind === "task" ? pending(entry.status) : entry.status !== "verified");
    const quotes = source.flatMap((fiche) => fiche.quotations.filter((item) => item.status === "open" && !item.historical));
    const stages = Object.fromEntries(Object.keys(report.current.sales_stages).map((stage) => [stage, 0]));
    const outcomes = { won: 0, lost: 0 };
    const payments = { cash: 0, financing: 0, leasing: 0, other: 0, mixed: 0, unspecified: 0 };
    for (const project of source.flatMap((fiche) => fiche.opportunities)) {
      const stage = project.fields.find((field) => field.field === "sales_stage" && field.status === "manual_override")?.value;
      if (stage === "won" || stage === "lost") {
        outcomes[stage]++;
      } else {
        stages[stage ?? "unassigned"]++;
        const payment = project.financing.find((field) => field.field === "payment_method"
          && ["explicit", "manual_override"].includes(field.status))?.value;
        payments[payment ?? "unspecified"]++;
      }
    }
    assert.equal(queue.counts.total, workflow.length + quotes.length + assistance.length);
    assert.equal(report.current.assistance_conversations, assistance.length);
    assert.equal(report.current.assistance_customers, new Set(assistance.map((thread) => thread.contact.id)).size);
    assert.equal(report.current.pending_quotations, quotes.length);
    assert.equal(report.current.callbacks, workflow.filter((entry) => entry.action === "callback").length);
    assert.equal(report.current.documents.received, workflow.filter((entry) => entry.status === "received").length);
    assert.equal(report.current.documents.requested, workflow.filter((entry) => entry.status === "requested").length);
    assert.equal(report.current.unread_messages, threads.reduce((total, thread) => total + thread.unread_count, 0));
    assert.deepEqual(report.current.sales_stages, stages);
    assert.deepEqual(report.current.payment_methods, payments);
    assert.deepEqual(report.activity.outcomes, outcomes);
  }

  await page.goto(`${fixture.origin}/pilotage`);
  await count(5);
  await compareFiches();
  await filter("Compte WhatsApp").selectOption(fixture.account);
  await filter("Étiquette").selectOption(fixture.label);
  await filter("Modèle").selectOption(fixture.model);
  await filter("Étape de vente").selectOption("qualified");
  await count(3);
  await activity().click();
  await stat("Qualifié", 1).waitFor();
  await stat("Comptant", 1).waitFor();
  await stat("Clients en attente d’assistance", 1).waitFor();
  await stat("Documents à vérifier", 1).waitFor();
  await stat("Renault Clio", 1).waitFor();
  await stat("Qualifié", 1).click();
  const drilldown = page.getByRole("dialog", { name: "Qualifié", exact: true });
  await drilldown.getByRole("link", { name: /Cliente de vérification/ }).click();
  assert.equal(new URL(page.url()).searchParams.get("record"), fixture.project);
  await ficheDialog.locator("[data-action-target]").getByRole("heading", { name: "Projet d’achat 1" }).waitFor();
  await closeFiche();
  await back.click();
  await drilldown.getByRole("button", { name: "Fermer le détail" }).click();
  await primary().click();

  await page.getByRole("link", { name: /Assistance humaine.*Rappel demandé/ }).click();
  const assistance = page.getByRole("dialog", { name: "Assistance humaine", exact: true });
  await assistance.getByRole("button", { name: "Résoudre l’assistance" }).click();
  await assistance.getByText("Assistance résolue").waitFor();
  await assistance.getByRole("button", { name: "Fermer", exact: true }).click();
  await back.click();
  await count(2);
  await activity().click();
  await stat("Clients en attente d’assistance", 0).waitFor();
  await compareFiches();
  assert.ok(eventTypes.has("assistance.updated"));
  assert.ok(eventTypes.has("notifications.updated"));
  await primary().click();

  await page.getByRole("button", { name: "Notifications", exact: true }).click();
  await alerts.getByText("4 non lues", { exact: true }).waitFor();
  await notice("Rappel de la Clio").getByText("Appel autorisé", { exact: true }).waitFor();
  await notice("Rappel de la Clio").getByRole("button", { name: "Marquer lue", exact: true }).click();
  await alerts.getByText("3 non lues", { exact: true }).waitFor();
  assert.equal((await actions("?action_type=callback")).counts.total, 1);
  await notice("Rappel de la Clio").getByRole("link", { name: /Ouvrir/ }).click();
  assert.equal(new URL(page.url()).searchParams.get("record"), fixture.callback);
  await ficheDialog.getByRole("button", { name: "Modifier : Rappel de la Clio" }).click();
  await editor("Modifier une action").getByLabel("Statut").selectOption("completed");
  await editor("Modifier une action").getByRole("button", { name: "Enregistrer" }).click();
  await ficheDialog.getByText("Terminé · Rappel téléphonique", { exact: false }).waitFor();
  await closeFiche();
  await page.getByRole("button", { name: "Retour aux notifications" }).click();
  await notice("Rappel de la Clio").getByText("Action clôturée ou modifiée", { exact: true }).waitFor();
  await closeAlerts();
  await count(1);
  await compareFiches();

  await page.getByRole("link", { name: /Document à vérifier.*Justificatif/ }).click();
  assert.equal(new URL(page.url()).searchParams.get("record"), fixture.document);
  await ficheDialog.getByRole("button", { name: "Modifier : Justificatif" }).click();
  await editor("Modifier un document").getByLabel("Statut").selectOption("verified");
  await editor("Modifier un document").getByRole("button", { name: "Enregistrer" }).click();
  await ficheDialog.getByText("Vérifié", { exact: true }).waitFor();
  await closeFiche();
  await back.click();
  await count(0);
  await activity().click();
  await stat("Documents à vérifier", 0).waitFor();
  await stat("Qualifié", 1).waitFor();
  await compareFiches();

  // Commit a manual stage edit from a separate HTTP request while the dashboard stays open.
  const revision = (await dossier(fixture.first)).revision;
  const stagePath = `${conversation(fixture.first)}/fiche/fields/${encodeURIComponent(`opportunity:${fixture.project}:sales_stage`)}`;
  await api(stagePath, { method: "PATCH", data: { expected_revision: revision, action: "set", value: "won" } });
  await stat("Qualifié", 0).waitFor();
  await stat("Comptant", 0).waitFor();
  await page.getByText("Aucun intérêt véhicule dans ce périmètre.", { exact: true }).waitFor();
  await filter("Étape de vente").selectOption("won");
  await stat("Ventes enregistrées", 1).click();
  const sale = page.getByRole("dialog", { name: "Ventes enregistrées", exact: true });
  await sale.getByText("1 au total", { exact: true }).waitFor();
  await sale.getByRole("button", { name: "Fermer le détail" }).click();
  await sale.waitFor({ state: "detached" });
  await compareFiches();
  assert.ok(eventTypes.has("fiche.updated"));

  await page.getByRole("button", { name: "Réinitialiser", exact: true }).click();
  await page.waitForURL((url) => url.search === "?view=activity");
  await stat("Devis en attente", 1).waitFor();
  assert.equal(await filter("Compte WhatsApp").inputValue(), "");
  await filter("Période d’activité").selectOption("custom");
  await page.getByLabel("Du", { exact: true }).fill("2000-01-01");
  await page.getByLabel("Au", { exact: true }).fill("2000-01-02");
  await page.getByRole("button", { name: "Appliquer" }).click();
  await stat("Ventes enregistrées", 0).waitFor();
  await stat("Conversations actives", 0).waitFor();
  const displayed = await page.getByRole("heading", { name: "Situation actuelle" }).locator("..").innerText();
  assert.match(displayed, /Devis en attente\s+1/, new URL(page.url()).search);
  await stat("Proposition", 1).waitFor();
  await primary().click();
  await count(2);
  await page.getByRole("link", { name: "Inbox", exact: true }).click();
  await page.getByRole("heading", { name: "Conversations", exact: true }).waitFor();
  await page.getByRole("link", { name: "Resources", exact: true }).click();
  await page.getByRole("heading", { name: "Resources", exact: true }).waitFor();
  const status = await api("/account/automatic-sending");
  assert.equal(status.enabled, false);
  assert.deepEqual(status.activity, []);
  assert.equal((await notices()).items.length, 4);
  assert.deepEqual(external, []);
  stdout.write("Commercial browser workflow and independent Client Fiche comparisons passed.\n");
} finally {
  await browser.close();
}
