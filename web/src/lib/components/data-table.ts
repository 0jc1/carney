import type { Snippet } from 'svelte';

type Value = string | number | boolean | null | undefined;

/** A column of a client-side table: ``value`` drives sorting, filtering and CSV export; ``cell``
 * (optional) renders it. */
export interface Column<T> {
	id: string;
	label: string;
	value: (row: T) => Value;
	cell?: Snippet<[T]>;
	/** CSV value when it differs from ``value``. */
	csv?: (row: T) => Value;
	align?: 'left' | 'right';
	sortable?: boolean;
	/** Extra classes for the header and cells, e.g. to hide a column on small screens. */
	class?: string;
}

/** Ascending order, with empty values last whatever the direction. */
export function compareValues(a: Value, b: Value, descending: boolean): number {
	const aEmpty = a === null || a === undefined || a === '';
	const bEmpty = b === null || b === undefined || b === '';
	if (aEmpty || bEmpty) return aEmpty === bEmpty ? 0 : aEmpty ? 1 : -1;
	const order =
		typeof a === 'number' && typeof b === 'number'
			? a - b
			: String(a).localeCompare(String(b), 'en', { numeric: true, sensitivity: 'base' });
	return descending ? -order : order;
}
