import { makeClipboardText, makeCsv, makeExcel, makePdf, printExport } from './inventory-export';

describe('inventory exports', () => {
  const columns = [{ id: 'name', label: 'Nom' }, { id: 'properties', label: 'Propriétés' }];

  it('exports selected columns, escaping CSV and spreadsheet formulas', () => {
    const csv = makeCsv(columns, [
      { name: '=2+2', properties: { text: 'a,"b"' }, hidden: 'not exported' },
      { name: 'normal', properties: null },
    ]);
    expect(csv).toBe('\ufeff"Nom","Propriétés"\r\n' +
      '"\'=2+2","{""text"":""a,\\""b\\""""}"\r\n"normal",""');
    expect(csv).not.toContain('not exported');
  });

  it('produces an Excel workbook containing the selected data', async () => {
    const blob = await makeExcel(columns, [{ name: 'machine', properties: { os: 'Linux' } }]);
    const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result as ArrayBuffer);
      reader.onerror = () => reject(reader.error);
      reader.readAsArrayBuffer(blob);
    });
    const { readSheet } = await import('read-excel-file/browser');
    expect(await readSheet(buffer)).toEqual([
      ['Nom', 'Propriétés'],
      ['machine', '{"os":"Linux"}'],
    ]);
  }, 20000);

  it('rejects values exceeding the Excel cell limit', async () => {
    await expect(makeExcel(columns, [{ name: 'x'.repeat(32768) }])).rejects.toThrow('CSV');
  });

  it('rejects JSON references instead of exporting incomplete documents', () => {
    expect(() => makeCsv(columns, [{
      name: 'machine', properties: { __oap_json_reference__: 'machine' },
    }])).toThrow('Redémarrez');
  });

  it('copies selected columns as escaped spreadsheet-safe tab-separated text', () => {
    expect(makeClipboardText(columns, [{ name: '=2+2', properties: 'a\t"b"' }]))
      .toBe('"Nom"\t"Propriétés"\r\n"\'=2+2"\t"a\t""b"""');
  });

  it('generates a PDF using all rows', async () => {
    const rows = Array.from({ length: 60 }, (_, index) => ({
      name: index === 0 ? 'première' : index === 59 ? 'dernière' : `ligne ${index}`,
      properties: { os: 'Linux' },
    }));
    const blob = await makePdf(columns, rows, 'Déploiements');
    const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result as ArrayBuffer);
      reader.onerror = () => reject(reader.error);
      reader.readAsArrayBuffer(blob);
    });
    expect(new TextDecoder().decode(buffer.slice(0, 5))).toBe('%PDF-');
    const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs');
    const pdf = await pdfjs.getDocument({ data: new Uint8Array(buffer), disableFontFace: true }).promise;
    expect(pdf.numPages).toBeGreaterThan(1);
    const pages = await Promise.all(Array.from({ length: pdf.numPages }, async (_, index) =>
      (await (await pdf.getPage(index + 1)).getTextContent()).items
        .map(item => 'str' in item ? item.str : '').join(' ')));
    const text = pages.join(' ');
    expect(text).toContain('première');
    expect(text).toContain('dernière');
    expect(text).toContain('Linux');
  }, 20000);

  it('refuses a PDF when the embedded font cannot render a character', async () => {
    await expect(makePdf(columns, [{ name: '東京', properties: '😀' }], 'Inventaire'))
      .rejects.toThrow('Utilisez CSV ou Excel');
  }, 20000);

  it('prints all selected values as text, without interpreting HTML', () => {
    const doc = document.implementation.createHTMLDocument();
    const target = { document: doc, focus: vi.fn(), print: vi.fn() };
    printExport(target, columns, [
      { name: '<img src=x onerror=alert(1)>', properties: { os: 'Linux' }, hidden: 'secret' },
      { name: 'last', properties: false },
    ], 'Inventaire');
    expect(doc.querySelectorAll('tbody tr')).toHaveLength(2);
    expect(doc.querySelector('tbody td')?.textContent).toBe('<img src=x onerror=alert(1)>');
    expect(doc.querySelector('img')).toBeNull();
    expect(doc.body.textContent).not.toContain('secret');
    expect(target.print).toHaveBeenCalledOnce();
  });
});
