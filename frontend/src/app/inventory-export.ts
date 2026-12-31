import { Buffer } from 'buffer';

export interface ExportColumn {
  id: string;
  label: string;
}

export function exportValue(row: object, column: string): string | number | boolean {
  const value: unknown = Object.entries(row).find(([key]) => key === column)?.[1];
  if (value == null) return '';
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return value;
  if (typeof value === 'object' && !Array.isArray(value) && '__oap_json_reference__' in value) {
    throw new Error('Document JSON incomplet. Redémarrez le backend OAP avant de réessayer.');
  }
  if (typeof value === 'object' && !Array.isArray(value) &&
      ['project', 'blueprint', 'deployment'].includes(column) && 'name' in value &&
      typeof value.name === 'string') return value.name;
  return JSON.stringify(value);
}

function delimitedCell(value: string | number | boolean): string {
  let text = String(value);
  if (typeof value === 'string' && /^[\s]*[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
}

export function makeCsv(columns: ExportColumn[], rows: object[]): string {
  return '\ufeff' + [
    columns.map(column => delimitedCell(column.label)).join(','),
    ...rows.map(row => columns.map(column => delimitedCell(exportValue(row, column.id))).join(',')),
  ].join('\r\n');
}

export function makeClipboardText(columns: ExportColumn[], rows: object[]): string {
  return [
    columns.map(column => delimitedCell(column.label)).join('\t'),
    ...rows.map(row => columns.map(column => delimitedCell(exportValue(row, column.id))).join('\t')),
  ].join('\r\n');
}

export async function makePdf(columns: ExportColumn[], rows: object[], title: string): Promise<Blob> {
  const [pdfModule, fontModule, fontkit] = await Promise.all([
    import('pdfmake/build/pdfmake'),
    import('pdfmake/build/vfs_fonts'),
    import('fontkit'),
  ]);
  const pdfMake = pdfModule.default;
  const files = fontModule.default;
  pdfMake.addVirtualFileSystem(files);
  const regular = fontkit.create(Buffer.from(files['Roboto-Regular.ttf'], 'base64'));
  const bold = fontkit.create(Buffer.from(files['Roboto-Medium.ttf'], 'base64'));
  if (!('hasGlyphForCodePoint' in regular) || !('hasGlyphForCodePoint' in bold)) {
    throw new Error('Impossible de vérifier la police PDF.');
  }
  const checked = new Set<number>();
  const checkText = (text: string): string => {
    for (const character of text) {
      const codePoint = character.codePointAt(0);
      if (codePoint === undefined || checked.has(codePoint) || '\n\r\t'.includes(character)) continue;
      if (!regular.hasGlyphForCodePoint(codePoint) || !bold.hasGlyphForCodePoint(codePoint)) {
        throw new Error(`Le caractère ${character} (U+${codePoint.toString(16).toUpperCase()}) n'est pas disponible dans la police PDF. Utilisez CSV ou Excel.`);
      }
      checked.add(codePoint);
    }
    return text;
  };
  const content = [
    { text: checkText(title), fontSize: 16, bold: true, margin: [0, 0, 0, 12] as [number, number, number, number] },
    ...rows.map((row, index) => ({
      stack: [
        { text: `${index + 1}`, bold: true, margin: [0, 6, 0, 3] as [number, number, number, number] },
        ...columns.map(column => ({
          text: [{ text: `${checkText(column.label)} : `, bold: true }, { text: checkText(String(exportValue(row, column.id))) }],
        })),
      ],
    })),
    ...(rows.length ? [] : [{ text: 'Aucun élément.' }]),
  ];
  return pdfMake.createPdf({ content, defaultStyle: { fontSize: 9 } }).getBlob();
}

export function printExport(target: Pick<Window, 'document' | 'focus' | 'print'>, columns: ExportColumn[], rows: object[], title: string): void {
  const doc = target.document;
  doc.title = title;
  const style = doc.createElement('style');
  style.textContent = 'body{font:12px sans-serif}table{border-collapse:collapse;width:100%}' +
    'th,td{border:1px solid #888;padding:4px;text-align:left;vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere}' +
    'thead{display:table-header-group}';
  doc.head.appendChild(style);
  const heading = doc.createElement('h1');
  heading.textContent = title;
  doc.body.appendChild(heading);
  const table = doc.createElement('table');
  const head = table.createTHead().insertRow();
  for (const column of columns) {
    const cell = doc.createElement('th');
    cell.scope = 'col';
    cell.textContent = column.label;
    head.appendChild(cell);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const column of columns) line.insertCell().textContent = String(exportValue(row, column.id));
  }
  doc.body.appendChild(table);
  target.focus();
  target.print();
}

export async function makeExcel(columns: ExportColumn[], rows: object[]): Promise<Blob> {
  if (rows.length >= 1048576) throw new Error('Trop de lignes pour Excel. Utilisez le format CSV.');
  if (columns.length > 16384) throw new Error('Trop de colonnes pour Excel. Utilisez le format CSV.');
  if (columns.some(column => column.label.length > 32767)) {
    throw new Error('Un titre dépasse la limite Excel de 32 767 caractères. Utilisez le format CSV.');
  }
  const { default: writeExcelFile } = await import('write-excel-file/browser');
  const sheet: (string | number | boolean)[][] = [columns.map(column => column.label)];
  for (const row of rows) {
    const values = columns.map(column => exportValue(row, column.id));
    if (values.some(value => typeof value === 'string' && value.length > 32767)) {
      throw new Error('Une valeur dépasse la limite Excel de 32 767 caractères. Utilisez le format CSV.');
    }
    sheet.push(values);
  }
  return writeExcelFile(sheet, { sheet: 'Inventaire' }).toBlob();
}

export function downloadExport(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
