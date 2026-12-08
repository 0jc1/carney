<script lang="ts">
	/** Ranked horizontal bars, one hue: a name, a bar and a figure per row (a meter list). */
	type Row = { name: string; value: number; figure: string; detail?: string };

	let { rows, label }: { rows: Row[]; label: string } = $props();
	const max = $derived(Math.max(0, ...rows.map((r) => r.value)));
</script>

<ul class="space-y-1.5" aria-label={label}>
	{#each rows as row (row.name)}
		<li
			class="grid grid-cols-[minmax(8rem,14rem)_1fr_4rem] items-center gap-3 text-sm"
			title={row.detail
				? `${row.name}: ${row.figure} (${row.detail})`
				: `${row.name}: ${row.figure}`}
		>
			<span class="truncate">{row.name}</span>
			<span class="h-3 overflow-visible">
				<span
					class="block h-3 rounded-r bg-chart-value"
					style="width: {max > 0 ? Math.max(0.5, (row.value / max) * 100) : 0}%"
				></span>
			</span>
			<span class="tabular text-right">{row.figure}</span>
		</li>
	{/each}
</ul>
