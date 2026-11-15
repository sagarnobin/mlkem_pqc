# ML-KEM PQC

This repository contains a React + TypeScript frontend and a FastAPI backend, alongside gateway, edge, and shared packages.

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
## Get started

```bash
git clone https://github.com/sagarnobin/mlkem_pqc.git
cd mlkem_pqc
```

### Frontend

Requires Node.js and npm. From the repository root, install the frontend dependencies and start the development server:

```bash
cd frontend
npm install
npm run dev
```

### Backend

For Python, Poetry, database, server, and test setup, follow the [backend setup guide](backend/README.md).