# diet-tracker-api

Personal prediabetes diet tracker microservice (FastAPI + SQLite/Cloud DB + Open Food Facts + Gemini API + PWA).

Built as the real-world microservice for the 3-repo DevOps/DevSecOps architecture:
- **CI:** Reusable GitHub Actions workflows from `devops-platform-config` (tests, Trivy, Gitleaks, AI Factory review, Docker build).
- **CD:** Deployed via Helm + ArgoCD from `gitops-harness` to the `apps` node in Kubernetes (and portable to 24/7 free cloud Docker hosting).
