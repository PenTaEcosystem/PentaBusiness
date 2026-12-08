# Bridge chay bang Docker (tu khoi dong lai cung Docker). Chay file nay sau khi sua ma hoac .env
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
docker compose -f "$here\compose.yaml" up -d --build
