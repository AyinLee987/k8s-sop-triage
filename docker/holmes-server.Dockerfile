# HolmesGPT's HTTP server for alert-triggered triage (docs/ALERTING.md section 8), built on the experiment runner image,
# so the server runs exactly the HolmesGPT commit and Python packages the experiments use. server.py is not part of the
# installed package, so it is fetched from the same commit.
# Build (from the repo root; scripts\Start-AlertTriage.ps1 does it):
#   docker build -t k8s-sop-holmes-server -f docker/holmes-server.Dockerfile docker
FROM k8s-sop-runner

ARG HOLMES_COMMIT=27c623ee3ab074734cf0d72964bafd11245b5f80

RUN curl -fsSL --create-dirs -o /opt/holmes-server/server.py \
        "https://raw.githubusercontent.com/HolmesGPT/holmesgpt/${HOLMES_COMMIT}/server.py" \
 && python -c "import ast; ast.parse(open('/opt/holmes-server/server.py').read())"

WORKDIR /work
ENTRYPOINT ["python"]
