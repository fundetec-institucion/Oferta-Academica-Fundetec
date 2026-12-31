# Plan de implementación — Portal comercial multiusuario FUNDETEC

## Objetivo
Permitir que el administrador principal cree y gestione perfiles comerciales con URL, usuario, contraseña, WhatsApp y formulario de Google Forms propios, manteniendo un catálogo y contenido institucional compartido.

## Enfoque técnico
- **Backend:** Flask en `app.py`, con tablas idempotentes para perfiles comerciales y sesiones independientes. Las contraseñas se almacenan únicamente como hashes Werkzeug.
- **Persistencia:** MySQL administrado cuando existe `DATABASE_URL`; SQLite local como respaldo de desarrollo. Las pruebas usan una base SQLite temporal y no escriben en la base productiva.
- **Autorización:** el administrador continúa usando `X-Admin-Token`; los asesores tienen `X-Advisor-Token` y un panel protegido en `/asesor/<slug>/panel` donde solo editan WhatsApp y URL de formulario. Los endpoints administrativos no aceptan tokens de asesor.
- **Configuración:** `/api/config?advisor=<slug>` parte de la configuración institucional compartida y sobrescribe solo WhatsApp, URL de formulario y datos del asesor. El formulario recibe `advisorSlug` para mantener el contexto; se aceptan URL completas de Google Forms y enlaces públicos `forms.gle`.
- **Rutas públicas:** cada perfil usa `/asesor/<slug>`, con `/asesor/:slug` declarado en el manifiesto de rutas.
- **Frontend:** el panel administrador incorpora creación, listado, edición de datos de contacto/formulario, activación/desactivación, restablecimiento de contraseña y apertura de URL. El catálogo y el contenido general no se duplican ni se entregan para edición al asesor.

## Diseño y privacidad
Se conserva la identidad visual existente de FUNDETEC: fondo claro, acentos verdes/azules, tarjetas redondeadas y jerarquía móvil. El nuevo módulo se ubica dentro del panel administrador y prioriza etiquetas claras, estados visibles y acciones reversibles. No se publica información institucional interna ni contraseñas; la URL pública de un asesor solo expone la configuración comercial autorizada.

## Estructura
- `app.py`: servidor Flask, autenticación, persistencia, configuración pública y endpoints multiusuario.
- `index.html`: interfaz pública y panel administrador.
- `dist/index.html`: salida estática sincronizada para publicación.
- `manus-routes.json`: rutas públicas, incluyendo rutas de asesor.
- `requirements.txt`: dependencias de ejecución, incluido `mysql-connector-python`.
- `app.config.ts`: identidad/logo del proyecto WebDev.
