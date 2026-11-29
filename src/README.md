# Source layout

- `api`: FastAPI application (REST API, security, storage, HTML interface).
- `services`: domain and ML logic shared by every client.
- `agents`, `data_generator`, `ml`: research pipeline used by `generate_and_train.py` for the experimental report.

Run the app from the project root: `uvicorn src.api.main:app --reload`.
