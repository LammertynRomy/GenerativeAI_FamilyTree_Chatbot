# Eén image voor alle Python-onderdelen van het project (nu de stamboomserver,
# later ook de verhalen-server, de agent en de Streamlit-app).
FROM python:3.12-slim

WORKDIR /app

# Eerst enkel requirements.txt kopiëren: zolang die niet wijzigt, hergebruikt Docker
# de laag met de geïnstalleerde pakketten en is een nieuwe build snel.
COPY requirements.txt .
# torch (nodig voor de embeddings in stap 5) eerst apart, uit de CPU-index van PyTorch:
# de standaardversie sleept ook GPU-bibliotheken mee (gigabytes) die we niet gebruiken.
RUN pip install --no-cache-dir torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Logs meteen tonen in plaats van ze te bufferen
ENV PYTHONUNBUFFERED=1
