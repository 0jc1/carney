<script lang="ts">
	/** The standing notice on backtest and analytics pages (NF-C3). */
	let { class: className = '' }: { class?: string } = $props();
</script>

<p
	class="rounded-md border border-estimate/40 bg-estimate/5 px-3 py-2 text-xs text-muted-foreground {className}"
	role="note"
>
	<span class="font-medium text-foreground">Not investment advice.</span> Past performance and backtests
	do not predict future results.
</p>
