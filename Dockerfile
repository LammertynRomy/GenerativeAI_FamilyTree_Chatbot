# Eén image voor alle Python-onderdelen van het project (nu de stamboomserver,
# later ook de verhalen-server, de agent en de Streamlit-app).
FROM python:3.12-slim

WORKDIR /app

# Eerst enkel requirements.txt kopiëren: zolang die niet wijzigt, hergebruikt Docker
# de laag met de geïnstalleerde pakketten en is een nieuwe build snel.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Logs meteen tonen in plaats van ze te bufferen
ENV PYTHONUNBUFFERED=1
