# diet-tracker-api (`v0.12.0`)

Microservicio **multiusuario privado** para seguimiento diario de nutrición, calorías, macros y control glucémico (prediabetes, diabetes, pérdida de peso o nutrición general), construido con **FastAPI + SQLite/PostgreSQL (Neon) + Gemini API + Open Food Facts + PWA**.

Forma parte de la arquitectura DevOps/DevSecOps en 3 repositorios:
- **CI:** Workflows reutilizables desde `devops-platform-config` (pytest, Bandit SAST, Trivy, Gitleaks, AI Factory review, build Docker y push a GHCR).
- **CD:** Despliegue vía Helm + ArgoCD desde `gitops-harness` en Kubernetes y despliegue continuo automático a Render.

## Funcionalidades principales

- **Análisis nutricional con Gemini (texto y foto):**
  - Desglosa cada ingrediente con **gramos, calorías, carbohidratos totales, fibra, proteína, grasas e índice glucémico (IG)**.
  - **Reconciliación aritmética determinista en backend:** valida que `carbs_g >= fiber_g` (evitando la doble resta de fibra entre convenio UE/EE.UU.), suma los totales del plato desde los ingredientes, pondera el IG mixto por carbohidratos netos y contrasta calorías con la fórmula de Atwater (`4*net_carbs + 2*fibra + 4*prot + 9*grasas`).
  - *Guardrail* `is_food` para rechazar entradas que no son comida y cadena automática de *fallback* entre modelos Gemini.
- **Edición rápida de pesos por ingrediente:**
  - Antes de guardar (en la vista previa de Gemini) y **en comidas ya guardadas** del Historial (`PATCH /api/v1/meals/{id}`), puedes ajustar los gramos de cualquier ingrediente y recalcular al instante calorías, macros, carga glucémica y semáforo.
- **Exportación a informe PDF clínico y legible para otros LLMs (`GET /api/v1/reports/pdf`):**
  - Generador PDF 1.4 **sin dependencias externas** (`app/services/pdf_report.py`), texto 100 % seleccionable con soporte completo de acentos en español (`WinAnsiEncoding`).
  - Incluye objetivos diarios del paciente, resumen del periodo (excluyendo el día actual incompleto de la media diaria), desglose día a día en hora local (`Europe/Madrid`), valores completos por plato, desglose de ingredientes/cantidades y consejos de Gemini.
  - Selector en la PWA para exportar el día seleccionado, últimos 7 / 14 / 30 días o un rango personalizado (máx. 90 días).
- **Objetivos personalizados y perfiles de salud:**
  - Perfiles `diabetes`, `prediabetes`, `weight_loss` y `general`, con cálculo asistido por Gemini (`POST /api/v1/profile/suggest-goals`) o ajuste manual.
- **Escaneo/búsqueda por código de barras:** integración asíncrona con Open Food Facts v2.
- **Seguridad (OWASP API Top 10):**
  - Cuentas privadas con `scrypt` + `INVITE_CODE`, cookies `HttpOnly` + `SameSite=Lax` + `Secure` firmadas con HMAC-SHA256 y expiración verificada.
  - Aislamiento estricto por usuario (BOLA / OWASP API1) en comidas, resúmenes, edición de pesos y exportación PDF.
  - *Rate limiting* dual por IP y usuario en login/registro, validación de *magic bytes* y límite de 5 MB en fotos, CSP estricta sin JS inline y respuestas `502` sanitizadas.

## Endpoints principales

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/health` | Probe de liveness/readiness y motor de almacenamiento (`sqlite` / `postgres`) |
| `GET` | `/api/v1/auth/status` | Estado de autenticación y perfil activo |
| `POST` | `/api/v1/auth/register` | Registro de cuenta privada con `INVITE_CODE` |
| `POST` | `/api/v1/auth/login` | Inicio de sesión (`username` + `pin`) con cookie `HttpOnly` |
| `POST` | `/api/v1/auth/logout` | Cierre de sesión |
| `GET` / `PUT` | `/api/v1/profile/goals` | Consulta y actualización de perfil y objetivos diarios |
| `POST` | `/api/v1/profile/suggest-goals` | Propuesta de objetivos personalizados con Gemini |
| `POST` | `/api/v1/meals/analyze` | Análisis nutricional desde texto natural |
| `POST` | `/api/v1/meals/analyze-photo` | Análisis nutricional desde foto (JPEG/PNG/WebP, máx. 5 MB) |
| `POST` | `/api/v1/meals` | Registrar una comida |
| `GET` | `/api/v1/meals?target_date=YYYY-MM-DD` | Listar comidas de una fecha |
| `PATCH` | `/api/v1/meals/{meal_id}` | Ajustar pesos (`ingredient_grams` o `grams`) y recalcular macros/glucemia |
| `DELETE` | `/api/v1/meals/{meal_id}` | Eliminar una comida propia |
| `GET` | `/api/v1/summary?target_date=YYYY-MM-DD` | Resumen diario de glucemia, calorías y macros |
| `GET` | `/api/v1/reports/pdf?start_date=...&end_date=...` | Descargar informe nutricional PDF (máx. 90 días) |
| `GET` | `/api/v1/barcode/{barcode}` | Consulta nutricional por código EAN/UPC en Open Food Facts |

## Desarrollo local y tests

```bash
# 1. Instalar dependencias
pip install -r requirements.txt -r requirements-dev.txt

# 2. Copiar plantilla de entorno (opcional, sin secretos en Git)
cp .env.example .env

# 3. Arrancar en local
uvicorn app.main:app --reload --port 8000

# 4. Ejecutar suite de tests
python -m pytest -v
```
