/** Client-side CSV export for tables that are fully loaded (UI-8). Large tables export on the
 * server instead, with every matching row. */

type Cell = string | number | boolean | null | undefined;

function escape(value: Cell): string {
	if (value === null || value === undefined) return '';
	let text = String(value);
	// A spreadsheet would run these as formulas (CSV injection).
	if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = "'" + text;
	return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

export function toCsv(header: string[], rows: Cell[][]): string {
	return [header, ...rows].map((row) => row.map(escape).join(',')).join('\r\n') + '\r\n';
}

export function download(filename: string, text: string): void {
	const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }));
	const link = document.createElement('a');
	link.href = url;
	link.download = filename;
	link.click();
	URL.revokeObjectURL(url);
}
