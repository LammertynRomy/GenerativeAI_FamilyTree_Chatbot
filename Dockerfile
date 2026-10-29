# Eén image voor alle Python-onderdelen van het project (de MCP-servers,
# de agent en later de Streamlit-app).
FROM python:3.12-slim

WORKDIR /app

# torch (nodig voor de embeddings in stap 5) eerst apart, uit de CPU-index van PyTorch:
# de standaardversie sleept ook GPU-bibliotheken mee (gigabytes) die we niet gebruiken.
# Vóór het kopiëren van requirements.txt: zo blijft deze grote laag hergebruikt als
# requirements.txt wijzigt.
RUN pip install --no-cache-dir torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu

# Dan enkel requirements.txt kopiëren: zolang die niet wijzigt, hergebruikt Docker
# de laag met de geïnstalleerde pakketten en is een nieuwe build snel.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Logs meteen tonen in plaats van ze te bufferen
ENV PYTHONUNBUFFERED=1
