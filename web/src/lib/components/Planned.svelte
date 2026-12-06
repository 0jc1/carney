<script lang="ts">
	/** Placeholder for a page that is specified but not built yet. */
	let { title, phase, refs }: { title: string; phase: number; refs: string } = $props();
</script>

<div class="space-y-2">
	<h1 class="text-2xl font-semibold tracking-tight">{title}</h1>
	<p class="text-sm text-muted-foreground">
		Not built yet: planned for delivery phase {phase} ({refs}). See <code>STORIES.md</code>.
	</p>
</div>
