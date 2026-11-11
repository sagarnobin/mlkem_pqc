# ML-KEM PQC

> **Status:** Only the frontend is available so far. The backend, gateway, edge, and shared packages are currently scaffolding.

## Project structure

```text
.
├── backend/       # Backend application, migrations, and tests
├── docs/          # Decisions, mockups, and specifications
├── edge/          # Edge package and tests
├── frontend/      # React + TypeScript dashboard
├── gateway/       # Gateway package and tests
├── scripts/       # Project setup and run scripts
└── shared/        # Shared PQC models, crypto, and protocol code
```
## Clone and get started

```bash
git clone https://github.com/sagarnobin/mlkem_pqc.git
cd mlkem_pqc/frontend
npm install
npm run dev

```