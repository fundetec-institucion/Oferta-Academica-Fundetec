/**
 * FUNDETEC · Normalización y control de duplicados en Google Sheets
 *
 * Uso:
 * 1. Abre la hoja vinculada al formulario.
 * 2. Extensiones > Apps Script y pega este archivo.
 * 3. Guarda y ejecuta crearTriggerFormulario una sola vez.
 * 4. Autoriza el acceso solicitado por Google.
 *
 * La clave de actualización es el número de documento. La fila original de
 * respuestas se conserva como tabla de trabajo, pero una nueva respuesta con
 * el mismo documento actualiza la fila existente y no deja una fila duplicada.
 */

function crearTriggerFormulario() {
  const libro = SpreadsheetApp.getActive();
  ScriptApp.getProjectTriggers()
    .filter(trigger => trigger.getHandlerFunction() === 'normalizarYConsolidar')
    .forEach(trigger => ScriptApp.deleteTrigger(trigger));

  ScriptApp.newTrigger('normalizarYConsolidar')
    .forSpreadsheet(libro)
    .onFormSubmit()
    .create();
}

// Esta vista no altera la hoja cruda vinculada a Google Forms.
// Mantiene exactamente el orden de diligenciamiento solicitado.
const ORDEN_REGISTRO = [
  ['PROGRAMA', ['programa']],
  ['MODALIDAD', ['modalidad']],
  ['TIPO DE DOCUMENTO DEL ESTUDIANTE', ['tipo', 'documento']],
  ['NÚMERO DE DOCUMENTO DEL ESTUDIANTE', ['documento', 'estudiante']],
  ['FECHA DE NACIMIENTO', ['fecha', 'nacimiento']],
  ['NOMBRES Y APELLIDOS DEL ESTUDIANTE', ['nombres', 'apellidos']],
  ['NÚMERO DE CELULAR (WHATSAPP DEL ESTUDIANTE)', ['celular', 'whatsapp']],
  ['CIUDAD DE RESIDENCIA', ['ciudad', 'residencia']],
  ['SEGUNDO NÚMERO DE CONTACTO', ['segundo', 'contacto']],
  ['CIUDAD DE GRADO', ['ciudad', 'grado']],
  ['CORREO ELECTRÓNICO', ['correo', 'electronico']],
  ['FECHA PAGO', ['fecha', 'pago']],
  ['ASESOR COMERCIAL', ['asesor', 'comercial']],
];

function obtenerHojaOrdenada(libro) {
  const nombre = 'REGISTROS ORDENADOS';
  return libro.getSheetByName(nombre) || libro.insertSheet(nombre);
}

function reconstruirRegistrosOrdenados() {
  const libro = SpreadsheetApp.getActive();
  const hojas = libro.getSheets().filter(hoja => hoja.getName() !== 'REGISTROS ORDENADOS');
  if (!hojas.length) return;
  const origen = hojas[0];
  const ultimaFila = origen.getLastRow();
  const ultimaColumna = origen.getLastColumn();
  if (ultimaFila < 1 || ultimaColumna < 1) return;
  const encabezados = origen.getRange(1, 1, 1, ultimaColumna).getDisplayValues()[0];
  const ordenada = obtenerHojaOrdenada(libro);
  ordenada.clearContents();
  ordenada.getRange(1, 1, 1, ORDEN_REGISTRO.length).setValues([ORDEN_REGISTRO.map(item => item[0])]);
  if (ultimaFila < 2) return;
  const filas = origen.getRange(2, 1, ultimaFila - 1, ultimaColumna).getValues();
  const salida = filas.map(fila => filaOrdenada(encabezados, fila));
  ordenada.getRange(2, 1, salida.length, ORDEN_REGISTRO.length).setValues(salida);
}

function filaOrdenada(encabezados, valores) {
  return ORDEN_REGISTRO.map(item => {
    const indice = item[0] === 'NÚMERO DE DOCUMENTO DEL ESTUDIANTE'
      ? buscarColumnaExcepto(encabezados, item[1], ['tipo'])
      : buscarColumna(encabezados, item[1]);
    return indice >= 0 ? valores[indice] : '';
  });
}

function actualizarRegistroOrdenado(libro, encabezados, valores) {
  const hoja = obtenerHojaOrdenada(libro);
  if (hoja.getLastRow() === 0) hoja.getRange(1, 1, 1, ORDEN_REGISTRO.length).setValues([ORDEN_REGISTRO.map(item => item[0])]);
  const fila = filaOrdenada(encabezados, valores);
  const indiceDocumento = 3;
  const documento = soloDigitos(fila[indiceDocumento]);
  const ultimaFila = hoja.getLastRow();
  if (documento && ultimaFila >= 2) {
    const documentos = hoja.getRange(2, indiceDocumento + 1, ultimaFila - 1, 1).getDisplayValues();
    for (let i = documentos.length - 1; i >= 0; i -= 1) {
      if (soloDigitos(documentos[i][0]) === documento) {
        hoja.getRange(i + 2, 1, 1, ORDEN_REGISTRO.length).setValues([fila]);
        return;
      }
    }
  }
  hoja.getRange(hoja.getLastRow() + 1, 1, 1, ORDEN_REGISTRO.length).setValues([fila]);
}

function normalizarYConsolidar(evento) {
  if (!evento || !evento.range) return;

  const hoja = evento.range.getSheet();
  const filaNueva = evento.range.getRow();
  const ultimaColumna = hoja.getLastColumn();
  if (filaNueva < 2 || ultimaColumna < 1) return;

  const encabezados = hoja.getRange(1, 1, 1, ultimaColumna).getDisplayValues()[0];
  const valores = hoja.getRange(filaNueva, 1, 1, ultimaColumna).getValues()[0];

  const indiceDocumento = buscarColumnaExcepto(encabezados, ['documento', 'estudiante'], ['tipo']);
  const indiceNombre = buscarColumna(encabezados, ['nombres', 'apellidos']);
  const indiceCorreo = buscarColumna(encabezados, ['correo', 'electronico']);
  const indiceCelular = buscarColumna(encabezados, ['celular', 'whatsapp']);
  const indiceContactoAdicional = buscarColumna(encabezados, ['segundo', 'contacto']);

  if (indiceNombre >= 0) valores[indiceNombre] = textoEnMayuscula(valores[indiceNombre]);
  if (indiceCorreo >= 0) valores[indiceCorreo] = textoEnMinuscula(valores[indiceCorreo]);
  if (indiceDocumento >= 0) valores[indiceDocumento] = soloDigitos(valores[indiceDocumento]);
  if (indiceCelular >= 0) valores[indiceCelular] = soloDigitos(valores[indiceCelular]);
  if (indiceContactoAdicional >= 0) valores[indiceContactoAdicional] = soloDigitos(valores[indiceContactoAdicional]);

  hoja.getRange(filaNueva, 1, 1, ultimaColumna).setValues([valores]);
  actualizarRegistroOrdenado(evento.source || SpreadsheetApp.getActive(), encabezados, valores);

  const documentoNuevo = indiceDocumento >= 0 ? String(valores[indiceDocumento] || '') : '';
  if (!documentoNuevo || indiceDocumento < 0 || filaNueva <= 2) return;

  const cantidadFilasAnteriores = filaNueva - 2;
  const documentosAnteriores = hoja
    .getRange(2, indiceDocumento + 1, cantidadFilasAnteriores, 1)
    .getDisplayValues();

  for (let i = 0; i < documentosAnteriores.length; i += 1) {
    const filaExistente = i + 2;
    if (soloDigitos(documentosAnteriores[i][0]) !== documentoNuevo) continue;

    // Actualiza el registro anterior con la respuesta más reciente.
    hoja.getRange(filaExistente, 1, 1, ultimaColumna).setValues([valores]);
    hoja.deleteRow(filaNueva);
    return;
  }
}

function buscarColumna(encabezados, palabras) {
  return encabezados.findIndex(encabezado => {
    const limpio = normalizarEncabezado(encabezado);
    return palabras.every(palabra => limpio.indexOf(normalizarEncabezado(palabra)) >= 0);
  });
}

function buscarColumnaExcepto(encabezados, palabras, excluir) {
  return encabezados.findIndex(encabezado => {
    const limpio = normalizarEncabezado(encabezado);
    return palabras.every(palabra => limpio.indexOf(normalizarEncabezado(palabra)) >= 0)
      && excluir.every(palabra => limpio.indexOf(normalizarEncabezado(palabra)) < 0);
  });
}

function normalizarEncabezado(valor) {
  return String(valor || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

function soloDigitos(valor) {
  return String(valor == null ? '' : valor).replace(/[^0-9]/g, '');
}

function textoEnMayuscula(valor) {
  return String(valor == null ? '' : valor).trim().toLocaleUpperCase('es-CO');
}

function textoEnMinuscula(valor) {
  return String(valor == null ? '' : valor).trim().toLocaleLowerCase('es-CO');
}
