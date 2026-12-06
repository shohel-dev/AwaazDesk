# Open-Source Attribution & AI-Assisted Development Disclosure

## Open-Source Dependencies

### Backend (Python)
| Package | Purpose | License |
|---|---|---|
| FastAPI | REST API framework & OpenAPI docs | MIT |
| Uvicorn | ASGI web server | BSD-3-Clause |
| SQLAlchemy | SQLite ORM & transaction management | MIT |
| Pydantic & Pydantic Settings | Schema validation & env configuration | MIT |
| python-dotenv | `.env` file loading | BSD-3-Clause |
| httpx | Async/sync HTTP client with timeouts | BSD-3-Clause |
| cyberwave (`0.7.6`) | Official Cyberwave Python SDK | Apache-2.0 / Package terms |
| pytest | Automated backend test runner | MIT |

### Frontend (TypeScript / React)
| Package | Purpose | License |
|---|---|---|
| React & React DOM (`19.x`) | Component UI library | MIT |
| Vite (`6.x`) | Frontend dev server & bundler | MIT |
| TypeScript (`5.x`) | Static type checking | Apache-2.0 |
| Tailwind CSS (`4.x`) & `@tailwindcss/vite` | Utility-first CSS styling | MIT |
| Lucide React | Crisp healthcare & UI vector icons | ISC |
| Google Fonts (`Plus Jakarta Sans`, `Noto Sans Devanagari`, `JetBrains Mono`) | Latin, Devanagari, and monospace typography | OFL-1.1 |

---

## Development Disclosure

AwaazDesk was built with human engineering review and AI-assisted prototyping. All application code, database constraints, safety guardrails, and API integrations are backed by automated backend tests (`pytest`) and TypeScript/Vite production builds (`npm run build`), with safeguards ensuring:
- No hardcoded API keys or hidden credentials.
- No fabricated external API successes when keys are missing or services fail.
- Clear distinction between deterministic demo mode and live API integrations.
