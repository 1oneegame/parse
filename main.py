import requests

from fastapi import FastAPI, HTTPException

from parser import normalize_city, parse_pricelist

app = FastAPI()

@app.get("/")
def root():
    return {
        "message": "Ok"
    }


@app.get("/pricelist/{city}")
def get_pricelist(city: str):
    normalized_city = normalize_city(city)

    try:
        services = parse_pricelist(normalized_city)
    except requests.RequestException as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to fetch pricelist for {normalized_city}",
        ) from exc

    return {
        "city": normalized_city,
        "count": len(services),
        "services": services,
    }