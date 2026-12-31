# FUNDETEC — paquete de traspaso para otra IA

Este paquete contiene la versión actual del portal multiusuario de FUNDETEC para que otra IA pueda revisarlo, modificarlo y desplegarlo.

## Qué contiene

- `index.html`: frontend principal completo en HTML, CSS embebido y JavaScript vanilla.
- `app.py`: backend Flask, API, autenticación administrativa y multiusuario, formularios, analítica y generación de archivos.
- `dist/index.html`: copia estática sincronizada que utiliza el despliegue actual.
- `assets/`: logotipos e imágenes institucionales usadas por el portal.
- `Dockerfile`: ejecución del portal Flask en contenedor, escuchando en el puerto `3000`.
- `requirements.txt`: dependencias Python.
- `manus-routes.json` y `dist/manus-routes.json`: rutas públicas del portal.
- `google-form-normalizer.gs`: script de normalización relacionado con Google Forms.
- `INTEGRATION_SOURCES.md`: URLs e identificadores públicos usados para la integración del formulario.
- `TODO.md` y `plan.md`: estado funcional y arquitectura del módulo multiusuario.
- `app.config.ts`: configuración de logo del proyecto.

## Ejecutar localmente

Requisitos: Python 3.11 o compatible.

```bash
python -m venv .venv
# Windows
.venv\\Scripts\\activate
# macOS/Linux
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Abrir: `http://127.0.0.1:3000/`

Para usar otro puerto:

```bash
# Windows PowerShell
$env:PORT=3000; python app.py
# macOS/Linux
PORT=3000 python app.py
```

## Ejecutar con Docker

```bash
docker build -t fundetec-portal .
docker run --rm -p 3000:3000 -v fundetec-datos:/data fundetec-portal
```

El volumen `fundetec-datos` conserva la base SQLite (configuración, asesores y estadísticas) entre despliegues. Sin ese volumen y sin `DATABASE_URL`, esos datos se pierden al recrear el contenedor.

## Variables de entorno

- `PORT`: puerto (`3000` por defecto).
- `DATABASE_URL`: conexión MySQL. Si falta, se usa SQLite.
- `FUNDETEC_DATA_DIR`: carpeta de la base SQLite (`/data` en Docker). Debe ser un disco persistente.
- `ADMIN_PASSWORD`: contraseña inicial del administrador; solo se usa mientras no haya una guardada. Si falta, el primer ingreso con `admin` / `admin123` obliga a crear una contraseña nueva: hazlo apenas publiques.
- `TRUST_PROXY=1`: actívala solo si el servicio está detrás de un proxy (Render, Railway, Nginx), para que el límite de intentos de ingreso se cuente por visitante.

## Asesores y Google Forms

El nombre de cada asesor debe existir, escrito igual, en la pregunta `ASESOR COMERCIAL` del formulario que use. Lo mismo aplica a las ciudades de grado y a los programas nuevos. Si el asesor usa un formulario propio, debe ser una copia del institucional con los mismos identificadores `entry.*`.

## Despliegue recomendado

GitHub almacena el código, pero no ejecuta por sí solo este backend Flask. Para poner el portal en línea se necesita conectar el repositorio a un servicio que ejecute Docker o Python, por ejemplo Render, Railway, Fly.io, Google Cloud Run o un VPS.

La configuración actual es una aplicación híbrida: el frontend sale de `dist/` y Flask atiende `/api/*`, `/healthz` y las rutas SPA. Si se usa un servicio que soporte Docker, se puede usar directamente el `Dockerfile` incluido.

## Supabase

La aplicación actual usa Flask con SQLite local como respaldo y MySQL cuando existe `DATABASE_URL`. Supabase utiliza PostgreSQL, por lo que **no basta con pegar la URL de Supabase**: otra IA debe migrar el código de conexión y las consultas SQL de `app.py` de MySQL a PostgreSQL, configurar las variables de entorno y probar autenticación, perfiles, analítica y formularios.

Una arquitectura recomendada sería:

1. GitHub: repositorio del código.
2. Supabase: PostgreSQL, almacenamiento y, si se desea, autenticación.
3. Render/Railway/Cloud Run/VPS: ejecución del backend Flask mediante el `Dockerfile`.
4. Dominio propio: apuntado al servicio que ejecuta Flask.

También es posible separar el frontend en un hosting estático y dejar Flask en un servicio backend, pero las rutas `/api/*` deberán apuntar al backend mediante proxy o una URL configurable.

## Convenios universitarios

La ficha única `/convenios` mantiene dentro de la misma categoría las cajas de INCCA y CENDA. Cada caja muestra directamente las rutas de homologación técnico → título profesional y abre el detalle completo al tocarla. El diseño fue validado en anchos móviles de 375px y 320px.

## Información que debe revisarse antes de publicar

- Revisar el número de WhatsApp institucional, cuentas de pago, URL de Google Forms y datos del asesor antes de compartir el repositorio con terceros.
- Los identificadores `entry.*` del formulario son públicos por su uso en el formulario, pero deben reemplazarse si se cambia el formulario.
- No incluir en un repositorio público tokens administrativos, variables `.env`, contraseñas ni credenciales de base de datos.
- Los documentos PDF fuente de convenios no están dentro de este ZIP porque no forman parte de los archivos activos del portal.
- La publicación anterior de Manus reportó despliegue técnico exitoso, pero el hosting público quedó sin dominio declarado y mostraba “este sitio está sin conexión”. Esta copia está preparada para ejecutarse fuera de ese hosting.

## Archivos principales que debe revisar la otra IA

1. `app.py` para backend, base de datos, autenticación y API.
2. `index.html` para interfaz y comportamiento del portal.
3. `dist/index.html` para mantener sincronizada la salida publicada.
4. `Dockerfile` y `requirements.txt` para producción.
5. `plan.md`, `TODO.md` e `INTEGRATION_SOURCES.md` para contexto funcional.

## Regla de sincronización

Cuando se modifique `index.html`, actualizar también `dist/index.html`:

```bash
cp index.html dist/index.html
cmp -s index.html dist/index.html
```

Los archivos de `dist/assets/` (logo de la cotización PDF) también se publican; no los borres.

## Comprobaciones mínimas

```bash
python -m py_compile app.py
node --check /tmp/fundetec-inline.js
python -m http.server 3000 --directory dist
```

Para revisar el JavaScript embebido antes de usar `node --check`:

```bash
python - <<'PY'
from pathlib import Path
import re
html = Path('index.html').read_text(encoding='utf-8')
scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.S | re.I)
Path('/tmp/fundetec-inline.js').write_text('\n'.join(scripts), encoding='utf-8')
PY
node --check /tmp/fundetec-inline.js
```

## Nota de seguridad

Este paquete contiene código y configuración de una institución real. Antes de subirlo a un repositorio público, revisar y retirar cualquier dato operativo que no deba quedar expuesto. Para una colaboración privada, usar un repositorio privado y variables de entorno.

## Datos dinámicos y respaldo para no perder información

Este ZIP conserva el código y los archivos estáticos, pero no contiene registros de base de datos porque `fundetec-local.db` no existe en la carpeta de trabajo y la configuración actual puede vivir en un MySQL administrado mediante `DATABASE_URL`.

Los datos que deben respaldarse aparte antes de cambiar de proveedor son:

- configuración editada desde el administrador;
- perfiles, usuarios y sesiones de asesores comerciales;
- historial de analítica;
- contraseñas almacenadas como hashes;
- cualquier archivo o imagen guardado en almacenamiento externo.

Si el origen usa MySQL, solicitar un volcado al administrador de la base de datos y no compartir la contraseña con la IA:

```bash
mysqldump --single-transaction --routines --triggers NOMBRE_BASE > fundetec-backup.sql
```

Si en una instalación local aparece `fundetec-local.db`, detener el servidor y copiarlo como respaldo privado:

```bash
cp fundetec-local.db fundetec-local-backup.db
```

Para una migración a Supabase, otra IA deberá transformar las tablas y consultas MySQL a PostgreSQL y cargar ese respaldo mediante una migración controlada. No borrar el origen hasta verificar que los perfiles, configuración, formularios y analítica aparecen correctamente en el nuevo servidor.

El ZIP entregado no contiene `.git`, `.env`, contraseñas, tokens, credenciales de base de datos ni archivos privados del entorno.

## Publicación en GitHub Pages (sin servidor)

- `index.html` (raíz) se publica en GitHub Pages; `dist/index.html` es la misma página para usar con `app.py`. Solo cambia la etiqueta `fundetec-modo`: `estatico` o `servidor`. Al editar una, repite el cambio en la otra.
- Funcionan los programas, los enlaces compartidos (`?ruta=/p/...`), WhatsApp, Wompi y la cotización PDF, que se genera en el navegador.
- La matrícula abre el formulario oficial de Google con el programa y la modalidad ya elegidos.
- El administrador, los perfiles de asesores y las estadísticas necesitan `app.py`, por eso no aparecen. Los precios, textos y fotos se cambian en `index.html`.
