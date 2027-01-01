# Adding an API endpoint

1. Choose the appropriate router in `backend/app/routes_*.py`. Register a new router in `app/main.py` if needed. Put fixed paths before a conflicting `/{id}` route.
2. Define request and response models in `app/schemas.py`. Use Pydantic constraints for bounds and required fields. Never return private fields in a public response model.
3. Use FastAPI dependencies for database sessions, authentication and rate limits. For example, a read-only route in an existing router can start with:

```python
from fastapi import Depends
from pydantic import BaseModel
from app.rate_limit import rate_limit

class ExampleStatus(BaseModel):
    ready: bool

@router.get("/example-status", response_model=ExampleStatus)
def example_status(_: None = Depends(rate_limit("analytics"))):
    return ExampleStatus(ready=True)
```

Choose an existing limiter only when its budget and identity match the endpoint. For a new operation, add a named budget in `app/rate_limit.py` and cover its limits in tests. The example is illustrative; use a distinct route and budget for the real feature.

4. Add tests under `backend/tests/` for success, validation, authorization and rate limiting as applicable. Follow the fixtures in `test_project_pages.py` or the relevant route test. For example:

```python
def test_example_status(client):
    response = client.get("/api/projects/example-status")
    assert response.status_code == 200
    assert response.json() == {"ready": True}
```

5. Update [the API reference](api.md) with the method, path, inputs, response and error cases. Run the focused tests and the suite described in [CONTRIBUTING](../CONTRIBUTING.md).
