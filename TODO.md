# TODO — Portal comercial multiusuario FUNDETEC

- [x] **Perfiles comerciales desde el administrador principal.** El administrador puede crear perfiles con nombre, usuario, contraseña, slug de URL, WhatsApp y URL de Google Forms; la contraseña no se devuelve ni se almacena en texto plano.
- [x] **Gestión y aislamiento de perfiles.** El administrador puede listar, editar contacto/formulario, activar o desactivar perfiles y restablecer contraseñas. Cada perfil tiene sesiones y token propios; un asesor no puede usar endpoints administrativos ni sobrescribir la configuración institucional u otro asesor.
- [x] **Acceso restringido del asesor.** `/asesor/:slug/panel` solicita sus credenciales y permite guardar únicamente su WhatsApp y URL de formulario mediante `X-Advisor-Token`; el catálogo y el contenido institucional permanecen fuera de su edición.
- [x] **URLs y configuración pública independientes.** `/asesor/:slug` se declara en el manifiesto y `/api/config?advisor=slug` conserva catálogo/contenido compartido, sustituyendo únicamente el contacto y formulario del asesor activo. Un perfil desactivado deja de resolver configuración pública.
- [x] **Integración del formulario.** El frontend envía el `advisorSlug` junto con el registro y normaliza las URLs de Google Forms aceptadas por el backend.
- [x] **Validación técnica.** `py_compile`, comprobación de sintaxis JavaScript y smoke test con SQLite temporal cubren login administrativo, creación/listado, login de asesor, configuración específica, desactivación y aislamiento de permisos.
- [ ] **Operación comercial posterior.** Crear en producción los perfiles reales desde el panel administrador y entregar a cada asesor su URL y credenciales por un canal seguro; esta acción requiere datos reales del equipo.
