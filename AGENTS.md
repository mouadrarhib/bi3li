# Bi3Li Development Instructions

Apply these instructions to all development tasks in this repository.

## Architecture

- Keep Bi3Li a feature-based modular monolith. Preserve the existing project structure.
- Build the backend with Python, FastAPI, Pydantic, and dependency injection.
- Keep routers, services, queries, models, and schemas separate within each backend feature.
- Build the frontend with React, TypeScript in strict mode, and Vite. Use reusable components.
- Use PostgreSQL, SQLAlchemy 2.0, synchronous Psycopg 3, and Alembic for database work.

## Frontend Design & UX

### Design Skills

- Use the installed Taste Skill for all frontend UI/UX design tasks and the installed Bang Motion skill for animations and micro-interactions. Apply both in accordance with the rules below.
- Read and follow each relevant `SKILL.md` before starting the frontend task. Do not invoke these skills for backend-only tasks.

### Visual Design

- Maintain a premium, modern, professional SaaS aesthetic. Keep Bi3Li branding, typography, colors, and spacing consistent across screens through reusable components and centralized design tokens.
- Prioritize simplicity, usability, accessibility, responsiveness, and performance. Avoid generic AI-generated layouts and excessive visual effects.
- Keep animations subtle, purposeful, and performant. Respect `prefers-reduced-motion`.
- Prepare layouts for future French and Arabic support: allow for longer translations and use logical layout properties for Arabic right-to-left (RTL) direction.

### Responsive Design

- Design mobile-first and adapt layouts for mobile, tablet, and desktop. Mobile must look and feel like a native app; desktop must provide a professional SaaS dashboard experience.
- Where appropriate, use bottom navigation for primary mobile destinations and sidebar navigation on desktop.
- On mobile, use compact headers, full-width layouts, and touch-friendly controls with targets of at least 44 × 44 CSS pixels.
- Replace complex desktop tables with mobile-friendly cards or lists. Prefer bottom sheets or full-screen dialogs on mobile.
- Account for mobile safe areas, dynamic viewport height, and virtual keyboards so content and controls remain reachable.
- Avoid horizontal overflow, horizontal scrolling, and hover-dependent interactions.
- Verify layouts at viewport widths of 360px, 390px, 430px, 768px, and 1440px.

## Code Quality

- Follow SOLID, DRY, KISS, and separation of concerns.
- Use type hints, meaningful names, and small, focused functions.
- Avoid overengineering, unnecessary dependencies, and unrelated refactoring.
- Use English for code, comments, and documentation.

## Testing

- Prioritize backend unit tests with `pytest` and `unittest.mock`.
- Put unit tests under `backend/tests/unit/`, mirroring the feature modules they cover.
- Mock database sessions, queries, external APIs, and dependencies. Unit tests must never make real database or network calls.
- Follow Arrange–Act–Assert and cover success cases, edge cases, and exceptions.
- Run relevant tests after changes. Add or run integration and end-to-end tests only when explicitly requested.
- Never weaken production logic to pass tests.

## Mandatory AI reliability validation

Report the highest **verified** status and the scope of evidence:

- **Implemented**: the change exists; no reliability claim.
- **Offline verified**: relevant unit tests and isolated PostgreSQL workflow regressions pass with reconstructed or replayed responses and simulated WhatsApp.
- **Live AI verified**: relevant offline gates pass and an explicitly authorized end-to-end DeepSeek evaluation passes with real completions and simulated dispatch.
- **Real WhatsApp verified**: separately approved delivery test, restricted to the authorized test number, with observed delivery evidence. Simulated submissions never count as delivery.

Every feature affecting DeepSeek, customer intelligence, conversation context, catalog
resolution, resources or AI-controlled sending must pass both relevant offline tests
and authorized live end-to-end evaluation before being declared AI-validated.
Unit-test counts and valid JSON alone are insufficient. Follow `backend/evaluation/README.md`;
never start paid calls automatically. Freeze expectations before testing, keep unseen
cases out of prompt development, and report first attempts separately from retests.
Require at least 95% eligible response success and correct resource selection on the
relevant unseen live suite, with zero ineligible/unauthorized dispatches, duplicates,
invented commercial claims or previously fixed regressions. Fail closed on unresolved
safety issues. Report counts, denominators, failures, limits and incomplete coverage.

## Security

- Never hardcode, log, or commit secrets.
- Store local secrets in `.env`, keep it out of Git, and maintain `.env.example` with placeholders.
- Never expose backend credentials to the frontend.
- Never perform destructive database operations without explicit approval.

## Workflow

- Implement only the requested milestone. Never anticipate future features.
- Ask before making significant architectural changes.
- Do not add Docker or deployment work unless requested.
- Never commit, push, or delete existing work without permission.
- Keep `README.md` updated when local setup or execution commands change.
- Keep responses concise. Summarize changes and verification results, and never claim something works without verifying it.
