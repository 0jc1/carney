<script lang="ts">
	/** One series of columns over ordered categories (quarters): one hue, 24px columns with
	 * 4px rounded tops, the last value labeled, every value on hover and keyboard focus. The
	 * page shows the same numbers in a table. */
	type Point = { label: string; value: number; detail?: string };

	let {
		points,
		format,
		label
	}: { points: Point[]; format: (value: number) => string; label: string } = $props();

	const HEIGHT = 160;
	const max = $derived(Math.max(0, ...points.map((p) => p.value)));
	let active = $state<number | null>(null);

	function height(value: number): number {
		return max > 0 ? Math.max(2, Math.round((value / max) * HEIGHT)) : 2;
	}
</script>

<figure class="space-y-2" aria-label={label}>
	<div class="relative">
		<div
			class="flex items-end gap-0.5 border-b border-border"
			style="height: {HEIGHT + 20}px"
			role="group"
		>
			{#each points as point, i (point.label)}
				<button
					type="button"
					class="group relative flex h-full min-w-6 flex-1 cursor-default flex-col items-center justify-end outline-none"
					aria-label="{point.label}: {format(point.value)}"
					onpointerenter={() => (active = i)}
					onpointerleave={() => (active = null)}
					onfocus={() => (active = i)}
					onblur={() => (active = null)}
				>
					{#if i === points.length - 1}
						<span class="tabular mb-1 text-xs font-medium text-foreground">
							{format(point.value)}
						</span>
					{/if}
					<div
						class="w-full max-w-6 rounded-t bg-chart-value transition-opacity group-hover:opacity-80 group-focus-visible:ring-2 group-focus-visible:ring-ring"
						style="height: {height(point.value)}px"
					></div>
					{#if active === i}
						<div
							class="pointer-events-none absolute bottom-full z-10 mb-1 rounded-md border bg-popover px-2 py-1 text-xs whitespace-nowrap text-popover-foreground shadow"
						>
							<div class="tabular font-semibold">{format(point.value)}</div>
							<div class="text-muted-foreground">{point.label}</div>
							{#if point.detail}<div class="text-muted-foreground">{point.detail}</div>{/if}
						</div>
					{/if}
				</button>
			{/each}
		</div>
	</div>
	{#if points.length <= 8}
		<div class="flex gap-0.5 text-xs text-muted-foreground">
			{#each points as point (point.label)}
				<div class="min-w-6 flex-1 truncate text-center">{point.label}</div>
			{/each}
		</div>
	{:else}
		<!-- Too many columns to label each: the first and last, at the ends of the axis. -->
		<div class="flex justify-between text-xs whitespace-nowrap text-muted-foreground">
			<span>{points[0].label}</span>
			<span>{points[points.length - 1].label}</span>
		</div>
	{/if}
</figure>
