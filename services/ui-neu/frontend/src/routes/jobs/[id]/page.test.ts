import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderComponent, screen, cleanup, waitFor, fireEvent, within } from '$lib/test-utils';
import Page from './+page.svelte';
import { createJob, createJobDetail, createTrack } from '$lib/components/__fixtures__/job';
import type { IdentityView, JobDiscMenuView, JobView, TrackView } from '$lib/types/api.gen';

// --- Mocks ---

const mockGoto = vi.fn();
vi.mock('$app/navigation', () => ({ goto: (...args: unknown[]) => mockGoto(...args) }));

vi.mock('$app/stores', async () => {
	const { writable } = await import('svelte/store');
	const _page = writable({ params: { id: 'job_42' } });
	return {
		page: { subscribe: _page.subscribe },
		// Test-only helper: simulate client-side navigation to another job.
		__setPageId: (id: string) => _page.set({ params: { id } })
	};
});

vi.mock('$lib/stores/auth', async () => {
	const { derived, writable } = await import('svelte/store');
	const _role = writable<string | null>('admin');
	return {
		role: { subscribe: _role.subscribe },
		isAdmin: derived(_role, (r) => r === 'admin'),
		// Test-only helper — not part of the real module's public API.
		__setRole: (r: string | null) => _role.set(r)
	};
});

vi.mock('$lib/api/jobs', () => ({
	fetchJob: vi.fn(() =>
		Promise.resolve({
			job: createJob({
				id: 'job_42',
				title: 'Test Movie',
				year: 2024,
				status: 'ripped',
				disc_type: 'bluray'
			}),
			tracks: [createTrack({ id: 'trk_1', source_ref: 'title_01.mkv', status: 'done' })],
			fingerprints: []
		})
	),
	updateTrack: vi.fn(() => Promise.resolve()),
	keepTracks: vi.fn(() => Promise.resolve()),
	retryFailedTitles: vi.fn(() => Promise.resolve({ job: {}, retried: 1, from_backup: true })),
	fetchNamingPreview: vi.fn(() => Promise.resolve({ job_output_dir: '', job_output_name: '', items: [] })),
	resolveJob: vi.fn(() => Promise.resolve({ job: createJob({ id: 'job_42' }), fan_out: [] })),
	acceptIdentitySuggestion: vi.fn(() => Promise.resolve({ job: createJob({ id: 'job_42' }), fan_out: [] })),
	applySession: vi.fn(() => Promise.resolve({ session_application: {}, tasks: [], collisions: [], idempotent: false })),
	searchMusicMetadata: vi.fn(() => Promise.resolve({ candidates: [] })),
	fetchMusicDetail: vi.fn(() => Promise.resolve({})),
	setJobMediaType: vi.fn(() => Promise.resolve(createJob({ id: 'job_42' }))),
	startWaitingJob: vi.fn(() => Promise.resolve(createJob({ id: 'job_42', status: 'ripping' }))),
	pauseWaitingJob: vi.fn(() => Promise.resolve(createJob({ id: 'job_42' }))),
	requestSubtitleOcr: vi.fn(() => Promise.resolve({ tasks: [], skipped: [] }))
}));

// The Match Episodes panel reads the job's identity on mount.
vi.mock('$lib/api/identity', () => ({
	fetchIdentity: vi.fn(() => new Promise(() => {})),
	matchIdentity: vi.fn(() => new Promise(() => {})),
	unpinIdentity: vi.fn(() => new Promise(() => {})),
	fetchEpisodes: vi.fn(() => new Promise(() => {}))
}));

vi.mock('$lib/api/sessions', () => ({
	fetchSessions: vi.fn(() => Promise.resolve([]))
}));

// ApplySessionDialog fetches the preset lists to enrich its recipe preview.
vi.mock('$lib/api/ripPresets', () => ({
	fetchRipPresets: vi.fn(() => Promise.resolve([]))
}));

vi.mock('$lib/api/transcodePresets', () => ({
	fetchTranscodePresets: vi.fn(() => Promise.resolve([]))
}));

vi.mock('$lib/api/logs', () => ({
	fetchStructuredLogContent: vi.fn(() => Promise.resolve({ entries: [] })),
	fetchStructuredTranscoderLogContent: vi.fn(() => Promise.resolve({ entries: [] })),
	fetchTranscoderLogForArmJob: vi.fn(() => Promise.resolve({ found: false })),
	fetchLogContent: vi.fn(() => Promise.resolve({ content: '' })),
	fetchJobLog: vi.fn(() => Promise.resolve([])),
	jobLogDownloadUrl: (id: string) => `/api/logs/${id}.zip`
}));

// The job log panel opens its own WS subscription for an active job (this
// suite's fixture job is 'ripped', a terminal status, so it never subscribes
// in practice) - stub the client so no real WebSocket gets created in jsdom.
vi.mock('$lib/api/ws', () => ({
	wsClient: { subscribe: vi.fn(() => vi.fn()), start: vi.fn(), stop: vi.fn() }
}));

// Capture the page's ripper-event listener so a test can fire an event for this job.
type RipperListener = (jobIds: Set<string>, eventTypes: Map<string, Set<string>>) => void;
const ripperListeners: RipperListener[] = [];
function fireRipperEvent(jobId: string, eventType: string) {
	ripperListeners.forEach((fn) => fn(new Set([jobId]), new Map([[jobId, new Set([eventType])]])));
}
vi.mock('$lib/stores/ripperEvents.svelte', () => ({
	startRipperEvents: vi.fn(),
	onRipperEvent: (fn: RipperListener) => {
		ripperListeners.push(fn);
		return () => ripperListeners.splice(ripperListeners.indexOf(fn), 1);
	}
}));

vi.mock('$lib/api/discMenus', () => ({
	fetchDiscMenu: vi.fn(),
	fetchDiscMenuImage: vi.fn(() => Promise.resolve('blob:x')),
	requestDiscMenuPreview: vi.fn(),
	updateMenuProposal: vi.fn(),
	createMenuProposal: vi.fn(),
	acceptAllMenuProposals: vi.fn(),
	buildDiscMenuPack: vi.fn(),
	deleteDiscMenuPack: vi.fn()
}));

vi.mock('$lib/api/settings', () => ({
	fetchSettings: vi.fn(() => Promise.resolve({ transcoder_config: { config: {} } }))
}));

import {
	fetchJob,
	updateTrack,
	fetchNamingPreview,
	setJobMediaType,
	startWaitingJob,
	keepTracks,
	retryFailedTitles,
	requestSubtitleOcr,
	acceptIdentitySuggestion
} from '$lib/api/jobs';
import { acceptAllMenuProposals, createMenuProposal, fetchDiscMenu } from '$lib/api/discMenus';
import { dashboard } from '$lib/stores/dashboard';
import * as authStore from '$lib/stores/auth';
import { fetchIdentity } from '$lib/api/identity';
import { ApiError } from '$lib/api/client';
const mockFetchJob = vi.mocked(fetchJob);
const mockUpdateTrack = vi.mocked(updateTrack);
const mockFetchNamingPreview = vi.mocked(fetchNamingPreview);
const defaultFetchJob = mockFetchJob.getMockImplementation()!;

describe('Job detail page (v3)', () => {
	afterEach(() => {
		cleanup();
		vi.clearAllMocks();
		// A test's own job never leaks into the next one.
		mockFetchJob.mockImplementation(defaultFetchJob);
	});

	it('renders the job title from the JobDetailView job', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByRole('heading', { name: 'Test Movie' })).toBeInTheDocument();
		});
	});

	it('polls the naming preview only every sixth poll once it answers 409 (no routed session)', async () => {
		const jobImpl = mockFetchJob.getMockImplementation();
		const previewImpl = mockFetchNamingPreview.getMockImplementation();
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			mockFetchJob.mockResolvedValue(createJobDetail({ job: createJob({ id: 'job_42', status: 'ripping' }) }));
			mockFetchNamingPreview.mockRejectedValue(new ApiError(409, 'job has no output template', null));
			renderComponent(Page);
			await waitFor(() => expect(mockFetchNamingPreview).toHaveBeenCalledTimes(1));
			await vi.advanceTimersByTimeAsync(11_000);
			await waitFor(() => expect(mockFetchJob.mock.calls.length).toBeGreaterThanOrEqual(3));
			expect(mockFetchNamingPreview).toHaveBeenCalledTimes(1);
			// ...but asks again every sixth poll, so a route added elsewhere shows up.
			await vi.advanceTimersByTimeAsync(20_000);
			await waitFor(() => expect(mockFetchNamingPreview).toHaveBeenCalledTimes(2));
		} finally {
			vi.useRealTimers();
			mockFetchJob.mockImplementation(jobImpl!);
			mockFetchNamingPreview.mockImplementation(previewImpl!);
		}
	});

	it('renders the breadcrumb', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByText('Dashboard')).toBeInTheDocument();
		});
	});

	it('renders the year from the job', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByText('(2024)')).toBeInTheDocument();
		});
	});

	it('renders tracks from JobDetailView.tracks', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByText('Tracks (1)')).toBeInTheDocument();
		});
		// Source column was replaced by Kind + Filename; assert on the Kind header.
		expect(screen.getByRole('columnheader', { name: 'Kind' })).toBeInTheDocument();
	});

	it('before the rip: the last kept title is locked, Keep all keeps the rest, Start needs one kept', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'awaiting_review', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_1', index: 0, status: 'queued', expected_duration_seconds: 1500 }),
				createTrack({ id: 'trk_2', index: 1, status: 'queued', excluded: true })
			],
			fingerprints: []
		});
		renderComponent(Page);
		const kept = await screen.findByRole('checkbox', { name: 'Keep track 0' });
		expect(kept).toBeDisabled();
		expect(kept.getAttribute('title')).toBe('At least one title has to be kept');
		expect(screen.getByTestId('keep-summary')).toHaveTextContent('Keeping 1 of 2 titles');
		expect(screen.getByTestId('review-gate-start')).not.toBeDisabled();
		await fireEvent.click(screen.getByRole('button', { name: 'Keep all' }));
		expect(vi.mocked(keepTracks)).toHaveBeenCalledWith('job_42', ['trk_2']);
	});

	it('shows the disc menu as its own row: ticked, or skipped with the reason and locked', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'awaiting_review', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_menu', kind: 'disc_menu', index: -1, source_ref: 'menu', status: 'queued' }),
				createTrack({ id: 'trk_1', index: 0, status: 'queued', expected_duration_seconds: 1500 })
			],
			fingerprints: []
		});
		renderComponent(Page);
		const menu = await screen.findByRole('checkbox', { name: 'Keep the disc menu' });
		expect(menu).not.toBeDisabled();
		expect(screen.getByTestId('menu-row')).toHaveTextContent('Disc menu');
		// The menu isn't the last kept title, and isn't counted as one.
		expect(screen.getByRole('checkbox', { name: 'Keep track 0' })).toBeDisabled();
		expect(screen.getByTestId('keep-summary')).toHaveTextContent('Keeping 1 of 1 titles and the disc menu');
		cleanup();

		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'awaiting_review', disc_type: 'bluray' }),
			tracks: [
				createTrack({
					id: 'trk_menu',
					kind: 'disc_menu',
					index: -1,
					source_ref: 'menu',
					status: 'skipped',
					excluded: true,
					last_error: "Java menus can't be played"
				}),
				createTrack({ id: 'trk_1', index: 0, status: 'queued' })
			],
			fingerprints: []
		});
		renderComponent(Page);
		const skipped = await screen.findByRole('checkbox', { name: 'Keep the disc menu' });
		expect(skipped).toBeDisabled();
		expect(skipped.getAttribute('title')).toBe("Java menus can't be played");
		expect(screen.getByTestId('menu-skip-reason')).toHaveTextContent("(Java menus can't be played)");
		expect(screen.queryByRole('button', { name: 'Keep all' })).toBeNull();
	});

	it('the gate Start waits while every title is left out', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'awaiting_review', disc_type: 'bluray' }),
			tracks: [createTrack({ id: 'trk_1', status: 'queued', excluded: true })],
			fingerprints: []
		});
		renderComponent(Page);
		expect(await screen.findByTestId('review-gate-nothing-kept')).toBeInTheDocument();
		expect(screen.getByTestId('review-gate-start')).toBeDisabled();
	});

	it('while ripping the boxes are locked; after it a title left out shows Skipped', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripping', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_1', index: 0, status: 'in_progress' }),
				createTrack({ id: 'trk_2', index: 1, status: 'queued', excluded: true })
			],
			fingerprints: []
		});
		renderComponent(Page);
		const box = await screen.findByRole('checkbox', { name: 'Keep track 1' });
		expect(box).toBeDisabled();
		expect(box.getAttribute('title')).toBe("Titles can't be changed while the disc is ripping");
		expect(screen.getByText('Skipped')).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Keep all' })).toBeNull();
	});

	it("shows the menu's names on the titles' rows and accepts them all", async () => {
		const menuName = (over: Record<string, unknown>) => ({
			id: 'mnp_op',
			job_id: 'job_42',
			track_id: 'trk_19',
			scan_title: 19,
			page: '3',
			button: 13,
			label: 'Textless OP',
			score: 0.9,
			plays: '00024.mpls',
			role: 'other' as const,
			name: 'Textless OP',
			episode_number: null,
			note: 'left out of the rip',
			status: 'proposed' as const,
			applied_path: null,
			last_error: null,
			created_at: '2026-11-15T00:00:00Z',
			updated_at: '2026-11-15T00:00:00Z',
			...over
		});
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripped', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_menu', kind: 'disc_menu', index: -1, source_ref: 'menu', status: 'done' }),
				createTrack({ id: 'trk_1', index: 0, status: 'done' }),
				createTrack({ id: 'trk_19', index: 19, status: 'queued', excluded: true, any_length: true })
			],
			fingerprints: []
		});
		vi.mocked(fetchDiscMenu).mockResolvedValue({
			track_id: 'trk_menu',
			track_status: 'done',
			can_preview: true,
			proposals: [
				menuName({}),
				menuName({ id: 'mnp_ep', track_id: 'trk_1', label: 'Episode 1', role: 'episode', status: 'info' })
			]
		});
		vi.mocked(acceptAllMenuProposals).mockResolvedValue({
			proposals: [menuName({ status: 'accepted' })],
			refused: { mnp_x: 'Show/other/Textless OP.mkv already exists' }
		});
		renderComponent(Page);
		const [row] = await screen.findAllByTestId('track-menu-name');
		expect(row).toHaveTextContent('Textless OP');
		expect(screen.getAllByTestId('track-menu-name')).toHaveLength(1);
		// The menu-name row is nested in its own title's group.
		expect(row).toHaveClass('job-detail-track-sub');
		expect(row.closest('tbody')?.querySelector('tr.table-row')?.id).toBe('track-row-trk_19');
		await fireEvent.click(screen.getByTestId('dm-accept-all'));
		expect(vi.mocked(acceptAllMenuProposals)).toHaveBeenCalledWith('job_42');
		expect(await screen.findByTestId('dm-refused')).toHaveTextContent('1 name was not accepted');
		vi.mocked(acceptAllMenuProposals).mockRejectedValueOnce(new Error('nope'));
		await fireEvent.click(screen.getByTestId('dm-accept-all'));
		expect(await screen.findByTestId('dm-refused')).toHaveTextContent('Could not accept the names: nope');
		cleanup();

		// A name for a title the page doesn't have yet (the preview made its row after the job loaded): load again.
		vi.mocked(fetchDiscMenu).mockResolvedValue({
			track_id: 'trk_menu',
			track_status: 'done',
			proposals: [menuName({ id: 'mnp_new', track_id: 'trk_20' })]
		});
		const before = mockFetchJob.mock.calls.length;
		renderComponent(Page);
		await waitFor(() => expect(mockFetchJob.mock.calls.length).toBeGreaterThanOrEqual(before + 2));
		expect(screen.queryByTestId('track-menu-name')).toBeNull();
	});

	it("the Episode cell opens a title's menu name, or names it by hand; a menu box jumps to its row", async () => {
		const opName = {
			id: 'mnp_op',
			job_id: 'job_42',
			track_id: 'trk_19',
			scan_title: 19,
			page: '1',
			button: 1,
			label: 'Clean Opening',
			score: 0.9,
			plays: '00051.mpls',
			role: 'other' as const,
			name: 'Clean Opening',
			episode_number: null,
			note: null,
			status: 'proposed' as const,
			applied_path: null,
			last_error: null,
			created_at: '2026-11-15T00:00:00Z',
			updated_at: '2026-11-15T00:00:00Z'
		};
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripped', disc_type: 'bluray', media_type: 'movie' }),
			tracks: [
				createTrack({ id: 'trk_menu', kind: 'disc_menu', index: -1, source_ref: 'menu', status: 'done' }),
				createTrack({ id: 'trk_4', index: 4, status: 'done' }),
				createTrack({ id: 'trk_19', index: 19, status: 'done' })
			],
			fingerprints: []
		});
		const menuView: JobDiscMenuView = {
			track_id: 'trk_menu',
			track_status: 'done',
			can_preview: true,
			preview: {
				task_id: 'txt_1',
				status: 'done',
				progress_pct: 100,
				disc: 'bd',
				notes: [],
				unsupported: [],
				truncated: false,
				pages: [
					{
						id: '1',
						at: 'm p1',
						language: 'eng',
						image: 'pages/1.jpg',
						size: [1920, 1080],
						buttons: [
							{
								id: 1,
								box: [10, 10, 200, 60],
								visible: true,
								label: 'Clean Opening',
								outcome: 'plays',
								plays: '00051.mpls',
								track_id: 'trk_19',
								proposal_id: 'mnp_op'
							}
						]
					}
				]
			},
			proposals: [opName]
		};
		vi.mocked(fetchDiscMenu).mockResolvedValue(menuView);
		const handName = {
			...opName,
			id: 'mnp_hand',
			track_id: 'trk_4',
			label: '',
			plays: 'set by hand',
			role: 'extra' as const,
			name: 'Ballet for Beginners',
			status: 'applied' as const
		};
		vi.mocked(createMenuProposal).mockImplementation(async () => {
			// The menu's next load has it too.
			vi.mocked(fetchDiscMenu).mockResolvedValue({ ...menuView, proposals: [opName, handName] });
			return handName;
		});
		const scrolled = vi.fn();
		Element.prototype.scrollIntoView = scrolled;
		renderComponent(Page);

		// The Disc menu panel sits above the Tracks table, and a movie disc's column is "Extra".
		const panel = await screen.findByTestId('disc-menu-panel');
		const table = screen.getByRole('table');
		expect(panel.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		expect(within(table).getByRole('columnheader', { name: 'Extra' })).toBeInTheDocument();
		expect(screen.queryByTestId('dm-hand-open')).toBeNull();

		// The menu names title 19: its name row is open; a click on its cell hides it, another shows it.
		const [, , cell19] = screen.getAllByTestId('track-name-cell');
		expect(await screen.findAllByTestId('track-menu-name')).toHaveLength(1);
		await fireEvent.click(cell19);
		expect(screen.queryByTestId('track-menu-name')).toBeNull();
		await fireEvent.click(cell19);
		expect(screen.getAllByTestId('track-menu-name')).toHaveLength(1);

		// Title 4 has no menu button: its cell opens the by-hand form.
		await fireEvent.click(screen.getAllByTestId('track-name-cell')[1]);
		await fireEvent.change(screen.getByTestId('dm-hand-role'), { target: { value: 'extra' } });
		await fireEvent.input(screen.getByTestId('dm-hand-name'), { target: { value: 'Ballet for Beginners' } });
		await fireEvent.click(screen.getByTestId('dm-hand-save'));
		await waitFor(() =>
			expect(vi.mocked(createMenuProposal)).toHaveBeenCalledWith('job_42', {
				track_id: 'trk_4',
				role: 'extra',
				name: 'Ballet for Beginners',
				episode_number: null
			})
		);
		// It shows as the title's menu name from then on.
		await waitFor(() => expect(screen.queryByTestId('dm-by-hand')).toBeNull());
		expect(screen.getAllByTestId('track-menu-name')).toHaveLength(2);

		// A box that plays a title brings its row to the top and highlights it.
		await fireEvent.click(cell19); // hidden again: the jump opens it
		await fireEvent.click(screen.getByTestId('dm-box'));
		const row = document.getElementById('track-row-trk_19')!;
		await waitFor(() => expect(row).toHaveClass('job-detail-row-flash'));
		expect(scrolled.mock.contexts).toContain(row);
		expect(scrolled).toHaveBeenLastCalledWith({ block: 'start', behavior: 'smooth' });
		expect(screen.getAllByTestId('track-menu-name')).toHaveLength(2);
	});

	it('retries the failed kept titles and says how the retry starts', async () => {
		const partial = {
			job: createJob({ id: 'job_42', status: 'ripped_partial', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_1', index: 0, status: 'done' }),
				createTrack({ id: 'trk_2', index: 1, status: 'failed', last_error: 'remux failed' }),
				createTrack({ id: 'trk_3', index: 2, status: 'failed', excluded: true })
			],
			fingerprints: []
		};
		mockFetchJob.mockResolvedValue(partial);
		renderComponent(Page);
		await fireEvent.click(await screen.findByRole('button', { name: 'Retry failed titles (1)' }));
		expect(vi.mocked(retryFailedTitles)).toHaveBeenCalledWith('job_42');
		expect(await screen.findByTestId('retry-note')).toHaveTextContent(
			'Ripping 1 title from the kept disc backup. No disc needed.'
		);
		cleanup();

		vi.mocked(retryFailedTitles).mockResolvedValueOnce({ job: partial.job, retried: 2, from_backup: false });
		renderComponent(Page);
		await fireEvent.click(await screen.findByRole('button', { name: 'Retry failed titles (1)' }));
		expect(await screen.findByTestId('retry-note')).toHaveTextContent(
			'Put the disc back in the drive: ARM rips 2 titles as soon as it goes in.'
		);
	});

	it('a failed disc whose backup failed and nothing ripped offers Retry backup and menu', async () => {
		const failed = {
			job: createJob({ id: 'job_42', status: 'failed', disc_type: 'bluray' }),
			tracks: [createTrack({ id: 'trk_1', index: 0, status: 'failed', last_error: 'makemkvcon refused' })],
			fingerprints: [],
			retry_backs_up: true
		};
		mockFetchJob.mockResolvedValue(failed);
		vi.mocked(retryFailedTitles).mockResolvedValueOnce({ job: failed.job, retried: 1, from_backup: false });
		renderComponent(Page);
		const card = await screen.findByTestId('retry-backup-card');
		// The titles' own retry would rip them from the disc: only this one is offered.
		expect(screen.queryByRole('button', { name: /Retry failed titles/ })).toBeNull();
		await fireEvent.click(screen.getByTestId('retry-backup'));
		expect(vi.mocked(retryFailedTitles)).toHaveBeenCalledWith('job_42');
		expect(await screen.findByTestId('retry-note')).toHaveTextContent(
			'Put the disc back in the drive: ARM backs it up and copies its menu as soon as it goes in.'
		);
		expect(card).toContainElement(screen.getByTestId('retry-note'));
	});

	it('the audio and subtitle tracks section starts closed', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripping', disc_type: 'bluray' }),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		const section = await screen.findByTestId('job-tracks-section');
		expect(section.tagName).toBe('DETAILS');
		expect(section).not.toHaveAttribute('open');
	});

	it("text subtitles: the Make text subtitles action and each track's OCR status", async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripped', disc_type: 'bluray' }),
			tracks: [
				createTrack({
					id: 'trk_1',
					status: 'done',
					transcode_status: 'done',
					subtitle_ocr_status: 'in_progress'
				})
			],
			fingerprints: [],
			subtitle_ocr: { override: null, default: true, effective: true, eligible_encodes: 1, with_text_subtitles: 0 }
		});
		vi.mocked(requestSubtitleOcr).mockResolvedValueOnce({
			tasks: [{ id: 'txt_9' } as never],
			skipped: []
		});
		renderComponent(Page);
		const status = await screen.findByTestId('track-ocr-status');
		expect(status).toHaveTextContent('Text subtitles');
		await fireEvent.click(screen.getByTestId('mts-open'));
		await waitFor(() => expect(vi.mocked(requestSubtitleOcr)).toHaveBeenCalledWith('job_42', false));
		expect(await screen.findByText('Text subtitles queued for 1 encode')).toBeInTheDocument();
	});

	it('text subtitles: no action while they are off or no encode wrote subtitle images', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripped', disc_type: 'bluray' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done' })],
			fingerprints: [],
			subtitle_ocr: { override: null, default: true, effective: true, eligible_encodes: 0, with_text_subtitles: 0 }
		});
		renderComponent(Page);
		await screen.findByTestId('apply-open');
		expect(screen.queryByTestId('mts-open')).toBeNull();
		expect(screen.queryByTestId('track-ocr-status')).toBeNull();
	});

	it('a ripped job rips the titles kept after the rip from its backup', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'ripped', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_1', index: 0, status: 'done', output_path: '/raw/j/t00.mkv' }),
				createTrack({ id: 'trk_2', index: 1, status: 'queued', output_path: null }),
				createTrack({ id: 'trk_3', index: 2, status: 'queued', output_path: null, excluded: true })
			],
			fingerprints: [],
			raw_backup: { size_bytes: 1024 ** 3, complete: true }
		});
		renderComponent(Page);
		await fireEvent.click(await screen.findByRole('button', { name: 'Rip remaining titles (1)' }));
		expect(vi.mocked(retryFailedTitles)).toHaveBeenCalledWith('job_42');
	});

	it('an armed job waits for its disc and offers no second retry', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				status: 'ripped_partial',
				disc_type: 'bluray',
				metadata_json: { flags: { retry_armed: true } }
			}),
			tracks: [createTrack({ id: 'trk_2', status: 'queued' }), createTrack({ id: 'trk_3', status: 'failed' })],
			fingerprints: []
		});
		renderComponent(Page);
		expect(await screen.findByTestId('retry-armed')).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Retry failed titles/ })).toBeNull();
	});

	it('a refused retry shows why', async () => {
		vi.mocked(retryFailedTitles).mockRejectedValueOnce(new Error('the drive is busy with another disc'));
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', status: 'failed', disc_type: 'bluray' }),
			tracks: [createTrack({ id: 'trk_2', status: 'failed' })],
			fingerprints: []
		});
		renderComponent(Page);
		await fireEvent.click(await screen.findByRole('button', { name: 'Retry failed titles (1)' }));
		expect(await screen.findByTestId('track-error')).toHaveTextContent(
			'Could not rip the remaining titles: the drive is busy with another disc'
		);
	});

	it('shows a kept raw backup under the tracks, and none when there is none', async () => {
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.queryByTestId('raw-backup')).toBeNull();
		cleanup();

		mockFetchJob.mockResolvedValueOnce({
			job: createJob({ id: 'job_42', status: 'ripped_partial', disc_type: 'bluray' }),
			tracks: [createTrack({ id: 'trk_1', status: 'failed' })],
			fingerprints: [],
			raw_backup: { size_bytes: 1024 ** 3, complete: true }
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByTestId('raw-backup-size')).toHaveTextContent('1 GB'));
	});

	it('renders the JobLogPanel with a link to the full job log', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByTestId('job-log-open')).toHaveAttribute('href', '/logs/job_42');
		});
	});

	it('reloads when client-side navigation changes the job id', async () => {
		renderComponent(Page);
		await waitFor(() => expect(mockFetchJob).toHaveBeenCalledWith('job_42'));
		const stores = (await import('$app/stores')) as unknown as { __setPageId: (id: string) => void };
		stores.__setPageId('job_43');
		await waitFor(() => expect(mockFetchJob).toHaveBeenCalledWith('job_43'));
		// The mocked store is module-wide: put the id back for the tests that follow.
		stores.__setPageId('job_42');
	});

	it('redirects to home on 404', async () => {
		mockFetchJob.mockRejectedValueOnce(new Error('404 Not Found'));
		renderComponent(Page);
		await waitFor(() => {
			expect(mockGoto).toHaveBeenCalledWith('/');
		});
	});

	// A disc still waiting for an identity: the dialog is the way to give it one.
	const awaitingIdentity = () => ({
		...createJobDetail({ tracks: [] }),
		job: createJob({ id: 'job_42', status: 'awaiting_user_id', title: null })
	});

	// The fork's video and CD jobs open the Identity panel instead (the next
	// test); a disc without it (data) has the dialog: Identify disc while it
	// waits for an identity, Edit identity after.
	it('labels the dialog button by whether a disc without the Identity panel waits for an identity', async () => {
		const jobImpl = mockFetchJob.getMockImplementation();
		try {
			mockFetchJob.mockResolvedValue({
				...createJobDetail({ tracks: [] }),
				job: createJob({ id: 'job_42', status: 'ripped', title: 'Test Movie', disc_type: 'data' })
			});
			renderComponent(Page);
			await waitFor(() => expect(screen.getByTestId('identify-open')).toHaveTextContent('Edit identity'));
			cleanup();
			const waiting = awaitingIdentity();
			mockFetchJob.mockResolvedValue({ ...waiting, job: { ...waiting.job, disc_type: 'data' } });
			renderComponent(Page);
			await waitFor(() => {
				expect(screen.getByTestId('identify-open')).toHaveTextContent('Identify disc');
			});
		} finally {
			mockFetchJob.mockImplementation(jobImpl!);
		}
	});

	it('the Identity button opens the panel, and Edit by hand opens the IdentifyDialog', async () => {
		renderComponent(Page);
		const btn = await screen.findByTestId('identify-open');
		expect(btn).toHaveTextContent('Identity');
		expect(screen.getByTestId('identity-toggle')).toHaveAttribute('aria-expanded', 'false');
		await fireEvent.click(btn);
		expect(screen.getByTestId('identity-toggle')).toHaveAttribute('aria-expanded', 'true');
		expect(screen.getByTestId('identity-step-search')).toBeInTheDocument();
		await fireEvent.click(screen.getByTestId('identify-manual'));
		await waitFor(() => {
			expect(screen.getByRole('dialog')).toBeInTheDocument();
			expect(screen.getByTestId('identify-submit')).toBeInTheDocument();
		});
	});

	it('Change poster on the poster opens the Identity panel at its search', async () => {
		renderComponent(Page);
		await fireEvent.click(await screen.findByTestId('poster-change'));
		await waitFor(() => expect(screen.getByTestId('identity-toggle')).toHaveAttribute('aria-expanded', 'true'));
		expect(screen.getByTestId('identity-step-search')).toBeInTheDocument();
	});

	it('shows the Apply session button and opens the ApplySessionDialog', async () => {
		renderComponent(Page);
		const btn = await screen.findByTestId('apply-open');
		await fireEvent.click(btn);
		await waitFor(() => {
			expect(screen.getByTestId('apply-session-select')).toBeInTheDocument();
		});
	});

	it("a CD's Identity panel is the music match", async () => {
		mockFetchJob.mockResolvedValueOnce({
			job: createJob({ id: 'job_cd', disc_type: 'cd', status: 'ripped', title: 'Abbey Road' }),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		await fireEvent.click(await screen.findByTestId('identity-toggle'));
		expect(screen.getByTestId('identity-step-music')).toBeInTheDocument();
		expect(screen.queryByTestId('identity-step-search')).not.toBeInTheDocument();
		expect(screen.queryByRole('radiogroup', { name: 'Media type' })).not.toBeInTheDocument();
	});

	it("a video disc's Identity panel has no music match", async () => {
		renderComponent(Page);
		await fireEvent.click(await screen.findByTestId('identity-toggle'));
		expect(screen.getByTestId('identity-step-search')).toBeInTheDocument();
		expect(screen.queryByTestId('identity-step-music')).not.toBeInTheDocument();
	});

	it('excludes a track via the Rip checkbox', async () => {
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getByText('Tracks (1)')).toBeInTheDocument();
		});
		// Single track row → exactly one Rip checkbox, checked for a non-excluded track.
		const checkbox = screen.getByRole('checkbox') as HTMLInputElement;
		expect(checkbox.checked).toBe(true);
		await fireEvent.click(checkbox);
		await waitFor(() => {
			expect(mockUpdateTrack).toHaveBeenCalledWith('job_42', 'trk_1', { excluded: true });
		});
	});

	it("shows the backend's reason when re-including a track is refused, and reverts the checkbox", async () => {
		const skipped = {
			job: createJob({ id: 'job_42', status: 'ripped' }),
			tracks: [createTrack({ id: 'trk_1', index: 3, excluded: true, output_path: null })],
			fingerprints: []
		};
		mockFetchJob.mockResolvedValue(skipped);
		mockUpdateTrack.mockRejectedValueOnce(
			new ApiError(409, 'track 3 has no ripped file; re-rip the disc to include it', {
				detail: 'track 3 has no ripped file; re-rip the disc to include it'
			})
		);
		renderComponent(Page);
		const checkbox = (await screen.findByRole('checkbox')) as HTMLInputElement;
		expect(checkbox.checked).toBe(false);
		await fireEvent.click(checkbox);
		expect(await screen.findByTestId('track-error')).toHaveTextContent(
			'Could not update the track: track 3 has no ripped file; re-rip the disc to include it'
		);
		expect(mockUpdateTrack).toHaveBeenCalledWith('job_42', 'trk_1', { excluded: false });
		expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
	});

	it('clears the refused-include message on the next successful toggle', async () => {
		mockUpdateTrack.mockRejectedValueOnce(new Error('nope'));
		renderComponent(Page);
		const checkbox = (await screen.findByRole('checkbox')) as HTMLInputElement;
		await fireEvent.click(checkbox);
		expect(await screen.findByTestId('track-error')).toHaveTextContent('nope');
		await fireEvent.click(screen.getByRole('checkbox'));
		await waitFor(() => expect(screen.queryByTestId('track-error')).not.toBeInTheDocument());
	});

	it('shows track length as H:MM:SS, a dimmed ~estimate before the rip, or a dash', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped', disc_type: 'bluray' }),
			tracks: [
				createTrack({ id: 'trk_1', index: 0, duration_seconds: 13078, expected_duration_seconds: 13000 }),
				createTrack({ id: 'trk_2', index: 1, duration_seconds: null, expected_duration_seconds: 1452 }),
				createTrack({ id: 'trk_3', index: 2, duration_seconds: null, expected_duration_seconds: null })
			],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => {
			expect(screen.getAllByTestId('track-duration')).toHaveLength(3);
		});
		const cells = screen.getAllByTestId('track-duration');
		expect(cells[0].textContent?.trim()).toBe('3:37:58');
		expect(cells[1].textContent?.trim()).toBe('~24:12');
		expect(cells[1].querySelector('.job-detail-track-faint')).not.toBeNull();
		expect(cells[2].textContent?.trim()).toBe('-');
	});

	it('renders filename and fingerprints; hides the fallback Tracklist when track rows exist', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				title: 'Test Album',
				disc_type: 'cd',
				status: 'ripped',
				metadata_json: { music: { tracks: [{ title: 'Opening', length_ms: 95000 }] } }
			}),
			tracks: [createTrack({ id: 'trk_1', kind: 'audio_track', status: 'done' })],
			fingerprints: [
				{ algo: 'crc64', value: 'ABCDEF0123456789' },
				{ algo: 'matrix256', value: 'c0ffee' + 'ab'.repeat(29) }
			]
		});
		mockFetchNamingPreview.mockResolvedValue({
			job_output_dir: 'Album',
			job_output_name: 'Album',
			items: [
				{
					track_id: 'trk_1',
					track_number: 1,
					output_path: 'Album/01 Opening.flac',
					output_dir: 'Album',
					output_name: '01 Opening.flac'
				}
			]
		});

		renderComponent(Page);

		// Disc fingerprints section renders its populated row.
		await waitFor(() => {
			expect(screen.getByText('Disc fingerprints')).toBeInTheDocument();
		});
		expect(screen.getByText('ABCDEF0123456789')).toBeInTheDocument();
		// matrix256 rides the same generic algo/value table as every other algo.
		expect(screen.getByText('matrix256')).toBeInTheDocument();
		expect(screen.getByText('c0ffee' + 'ab'.repeat(29))).toBeInTheDocument();

		// Filename cell renders the naming-preview output_name.
		expect(screen.getByText('01 Opening.flac')).toBeInTheDocument();

		// The metadata_json Tracklist is a FALLBACK: with real track rows present
		// it must NOT render (the Tracks table is authoritative), matching neu.
		expect(screen.queryByText('Tracklist')).not.toBeInTheDocument();
	});

	it('renders the fallback Tracklist when there are no track rows', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				title: 'Test Album',
				disc_type: 'cd',
				status: 'ripped',
				metadata_json: { music: { tracks: [{ title: 'Opening', length_ms: 95000 }] } }
			}),
			tracks: [],
			fingerprints: []
		});

		renderComponent(Page);

		// With no Track rows, the MusicBrainz tracklist is shown as a fallback.
		await waitFor(() => {
			expect(screen.getByText('Tracklist')).toBeInTheDocument();
		});
		expect(screen.getByText('Opening')).toBeInTheDocument();
	});

	it('renders the Raw metadata as a collapsible JSON tree', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				title: 'Test Movie',
				status: 'ripped',
				metadata_json: {
					imdb_id: 'tt9999999',
					scan_result: { disc_type: 'bluray', titles: [{ index: 0, duration_seconds: 0 }] }
				}
			}),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);

		const toggle = await screen.findByRole('button', { name: 'Raw metadata' });
		// Collapsed initially: the top-level keys are not yet shown.
		expect(screen.queryByText('scan_result')).not.toBeInTheDocument();
		await fireEvent.click(toggle);
		await waitFor(() => {
			// Top-level keys render as tree node names.
			expect(screen.getByText('imdb_id')).toBeInTheDocument();
			expect(screen.getByText('scan_result')).toBeInTheDocument();
			// scan_result is open one level (depth 1) → its child "titles" disclosure shows.
			expect(screen.getByText('titles')).toBeInTheDocument();
		});
	});

	it('omits the Raw metadata section when metadata_json is empty', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Bare', status: 'ripped', metadata_json: {} }),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByRole('heading', { name: 'Bare' })).toBeInTheDocument());
		expect(screen.queryByRole('button', { name: 'Raw metadata' })).not.toBeInTheDocument();
	});

	it('renders a track poster thumbnail and IMDb link when present', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped' }),
			tracks: [
				createTrack({
					id: 'trk_1',
					status: 'done',
					title: 'Feature',
					imdb_id: 'tt5555555',
					poster_url: 'https://example.test/p.jpg'
				})
			],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		const imdb = screen.getByRole('link', { name: 'IMDb' });
		expect(imdb.getAttribute('href')).toBe('https://www.imdb.com/title/tt5555555');
		expect(
			document.querySelector('img[src="/api/images/proxy?url=https%3A%2F%2Fexample.test%2Fp.jpg"]')
		).not.toBeNull();
	});

	it('shows the encoder frame rate beside an in-progress transcode (D-248)', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped' }),
			tracks: [
				createTrack({
					id: 'trk_1',
					status: 'done',
					transcode_status: 'in_progress',
					transcode_fps: 45.67,
					transcode_avg_fps: 23.46
				}),
				createTrack({ id: 'trk_2', status: 'done', transcode_status: 'done', transcode_fps: 45.67 })
			],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (2)')).toBeInTheDocument());
		// Only the running task shows a rate; the finished one keeps the badge alone.
		expect(screen.getByTitle('Encoder frame rate')).toHaveTextContent('45.7 fps (avg 23.5)');
	});

	it('renders an Episode column only when a track is a series', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Show', status: 'ripped' }),
			tracks: [
				createTrack({
					id: 'trk_1',
					status: 'done',
					role: 'episode',
					episode_number: 3,
					episode_name: 'The One With The Test'
				})
			],
			fingerprints: []
		});
		mockFetchNamingPreview.mockResolvedValue({ job_output_dir: '', job_output_name: '', items: [] });
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.getByRole('columnheader', { name: 'Episode' })).toBeInTheDocument();
		expect(screen.getByText('The One With The Test')).toBeInTheDocument();
	});

	// The fork's Episode cell keeps the episode; the generated name is in Filename.
	it('the Episode column keeps the episode once a session names the track, which Filename shows', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Show', status: 'ripped' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done', role: 'episode', episode_number: 3, episode_name: 'Ep 3' })],
			fingerprints: []
		});
		mockFetchNamingPreview.mockResolvedValue({
			job_output_dir: '/media/tv/Show/Season 01',
			job_output_name: 'Show',
			items: [
				{
					track_id: 'trk_1',
					output_name: 'Show - S01E03 - Ep 3.mkv',
					output_path: '/media/tv/Show/Season 01/Show - S01E03 - Ep 3.mkv'
				}
			]
		} as never);
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		await waitFor(() => expect(screen.getAllByText('Show - S01E03 - Ep 3.mkv').length).toBeGreaterThan(0));
		expect(screen.getByText('Ep 3')).toBeInTheDocument();
	});

	it('omits the Episode column for non-series tracks', async () => {
		// default mockFetchJob: one non-series track
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done' })],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.queryByRole('columnheader', { name: 'Episode' })).not.toBeInTheDocument();
	});

	it('shows the Episode column for a TV job whose tracks have no role and no episode_number yet', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Show', status: 'ripped', media_type: 'tv' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done', role: null })],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.getByRole('columnheader', { name: 'Episode' })).toBeInTheDocument();
	});

	it('omits the Episode column for a TV job whose only track is role main', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Show', status: 'ripped', media_type: 'tv' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done', role: 'main' })],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.queryByRole('columnheader', { name: 'Episode' })).not.toBeInTheDocument();
	});

	it('renders an edition badge when set', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped' }),
			tracks: [createTrack({ id: 'trk_1', status: 'done', title: 'Feature', edition: "Director's Cut" })],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByText('Tracks (1)')).toBeInTheDocument());
		expect(screen.getByText("Director's Cut")).toBeInTheDocument();
	});

	it('renders IMDb, Multi-Title, and Source badges in the title bar when present', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				title: 'Test Movie',
				status: 'ripped',
				disc_type: 'bluray',
				metadata_json: {
					identity: { provider: 'tmdb', external_ids: { imdb: 'tt7777777' } },
					provider_raw: { arm_server: { multi_title: true, source_type: 'iso' } }
				}
			}),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByRole('heading', { name: 'Test Movie' })).toBeInTheDocument());
		// IMDb appears both as a grid link and a header pill — at least one link to the title page.
		const imdbLinks = screen.getAllByRole('link', { name: 'IMDb' });
		expect(imdbLinks.some((a) => a.getAttribute('href') === 'https://www.imdb.com/title/tt7777777')).toBe(true);
		expect(screen.getByText('Multi-Title')).toBeInTheDocument();
		expect(screen.getByText('ISO')).toBeInTheDocument();
	});

	it('omits header badges when metadata_json lacks them', async () => {
		// explicit empty metadata_json — no badge data present
		mockFetchJob.mockResolvedValue({
			job: createJob({ id: 'job_42', title: 'Test Movie', status: 'ripped', disc_type: 'bluray', metadata_json: {} }),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByRole('heading', { name: 'Test Movie' })).toBeInTheDocument());
		expect(screen.queryByText('Multi-Title')).not.toBeInTheDocument();
		expect(screen.queryByText('ISO')).not.toBeInTheDocument();
		expect(screen.queryByText('Folder')).not.toBeInTheDocument();
	});

	it('does not show the IMDb header pill for a music disc', async () => {
		mockFetchJob.mockResolvedValue({
			job: createJob({
				id: 'job_42',
				title: 'Abbey Road',
				status: 'ripped',
				disc_type: 'cd',
				metadata_json: { imdb_id: 'tt0000000' }
			}),
			tracks: [],
			fingerprints: []
		});
		renderComponent(Page);
		await waitFor(() => expect(screen.getByRole('heading', { name: 'Abbey Road' })).toBeInTheDocument());
		// No IMDb pill/link for music (grid also suppresses it via not-music gate in neu; here disc_type cd).
		expect(screen.queryByRole('link', { name: 'IMDb' })).not.toBeInTheDocument();
	});

	it('shows a Transcode badge when the track has a transcode_status', async () => {
		mockFetchJob.mockResolvedValueOnce({
			job: createJob({
				id: 'job_42',
				status: 'ripped',
				// Not live: a live job opens the log panel, which has its own "Transcode" label.
				transcode_progress: { state: 'done', tasks_total: 1, tasks_done: 1, tasks_failed: 0, percent: 100 }
			}),
			tracks: [
				createTrack({ id: 'trk_1', source_ref: 'title_01.mkv', status: 'done', transcode_status: 'failed' } as any)
			],
			fingerprints: []
		} as any);
		renderComponent(Page);
		// "Transcode" is the column header; the track's Transcode cell renders the
		// failed badge.
		await waitFor(() => expect(screen.getByText('Transcode')).toBeInTheDocument());
		expect(screen.getByText('Failed')).toBeInTheDocument();
	});

	it('shows only the rip badge when transcode_status is null', async () => {
		mockFetchJob.mockResolvedValueOnce({
			job: createJob({ id: 'job_42', status: 'ripped' }),
			tracks: [createTrack({ id: 'trk_2', source_ref: 'title_02.mkv', status: 'done', transcode_status: null } as any)],
			fingerprints: []
		} as any);
		renderComponent(Page);
		// The track's Transcode cell shows a dash (no transcode task yet).
		// Scope to the Transcode <td> (data-label="Transcode") — other cells also
		// render "-", so a global getByText('—') is ambiguous.
		await waitFor(() => expect(screen.getByText('Done')).toBeInTheDocument());
		const transcodeCell = document.querySelector('td[data-label="Transcode"]');
		expect(transcodeCell?.textContent?.trim()).toBe('-');
	});
	describe('review gate', () => {
		// A JobDetailView built directly: createJobDetail() reads job overrides
		// from its top level, not from a `job` key.
		const detailOf = (job: JobView) => ({ job, tracks: [], fingerprints: [] });
		const held = () =>
			detailOf(
				createJob({
					id: 'job_42',
					title: 'Held Movie',
					status: 'awaiting_review',
					wait_start_time: new Date().toISOString()
				})
			);

		const defaultJobImpl = mockFetchJob.getMockImplementation();
		afterEach(() => {
			dashboard.update((d) => ({ ...d, review_requires_confirm: false, manual_wait_seconds: 60 }));
			mockFetchJob.mockImplementation(defaultJobImpl!);
		});

		it('a held disc waits for a confirm in mandatory-confirm mode and starts from the job page', async () => {
			dashboard.update((d) => ({ ...d, review_requires_confirm: true }));
			mockFetchJob.mockResolvedValue(held());
			renderComponent(Page);
			expect(await screen.findByTestId('review-gate-panel')).toBeInTheDocument();
			expect(screen.getByTestId('review-wait-confirm')).toHaveTextContent('Waiting for your confirmation');
			expect(screen.queryByTitle('Pause timer')).not.toBeInTheDocument();
			await fireEvent.click(screen.getByRole('button', { name: 'Confirm & start rip' }));
			await waitFor(() => expect(startWaitingJob).toHaveBeenCalledWith('job_42'));
		});

		it('timed mode keeps the countdown and its per-job pause', async () => {
			mockFetchJob.mockResolvedValue(held());
			renderComponent(Page);
			expect(await screen.findByTestId('review-gate-panel')).toBeInTheDocument();
			expect(screen.queryByTestId('review-wait-confirm')).not.toBeInTheDocument();
			expect(screen.getByTitle('Pause timer')).toBeInTheDocument();
			expect(screen.getByRole('button', { name: 'Start rip now' })).toBeInTheDocument();
		});

		it('has no review panel once the disc has left the gate', async () => {
			mockFetchJob.mockResolvedValue(detailOf(createJob({ id: 'job_42', title: 'Ripped Movie', status: 'ripped' })));
			renderComponent(Page);
			await screen.findByRole('heading', { name: 'Ripped Movie' });
			expect(screen.queryByTestId('review-gate-panel')).not.toBeInTheDocument();
		});
	});

	describe('held identity suggestion', () => {
		const held = () => ({
			job: createJob({
				id: 'job_42',
				status: 'awaiting_review',
				title: 'MY_DISC',
				disc_type: 'bluray',
				wait_start_time: null,
				metadata_json: {
					identity_suggestion: {
						provider: 'tmdb',
						title: 'Iron Man',
						year: 2008,
						kind: 'movie',
						poster_url: 'https://image.tmdb.org/t/p/w500/abc.jpg',
						external_ids: {},
						overview: null,
						payload: {},
						suggested_at: '2026-10-15T10:00:00Z'
					},
					flags: { unidentified: true }
				} as never
			}),
			tracks: [],
			fingerprints: []
		});

		it('shows the banner in the header and Use this title reloads the job', async () => {
			const original = mockFetchJob.getMockImplementation();
			mockFetchJob.mockImplementation(() => Promise.resolve(held()));
			try {
				renderComponent(Page);
				const banner = await screen.findByTestId('identity-suggestion');
				expect(banner.closest('.job-detail-header-card')).not.toBeNull();
				expect(screen.getByText('Iron Man (2008)')).toBeInTheDocument();
				const calls = mockFetchJob.mock.calls.length;
				await fireEvent.click(screen.getByRole('button', { name: 'Use this title' }));
				await waitFor(() => expect(acceptIdentitySuggestion).toHaveBeenCalledWith('job_42'));
				await waitFor(() => expect(mockFetchJob.mock.calls.length).toBeGreaterThan(calls));
			} finally {
				mockFetchJob.mockImplementation(original!);
			}
		});

		it('accepting hands the resolve response on, so resumed sessions are announced', async () => {
			const original = mockFetchJob.getMockImplementation();
			mockFetchJob.mockImplementation(() => Promise.resolve(held()));
			vi.mocked(acceptIdentitySuggestion).mockResolvedValueOnce({
				job: createJob({ id: 'job_42' }),
				fan_out: [{}, {}]
			} as never);
			try {
				renderComponent(Page);
				await fireEvent.click(await screen.findByRole('button', { name: 'Use this title' }));
				expect(await screen.findByTestId('action-note')).toHaveTextContent('2 sessions resumed');
			} finally {
				mockFetchJob.mockImplementation(original!);
			}
		});

		it('Search instead opens the identify dialog', async () => {
			const original = mockFetchJob.getMockImplementation();
			mockFetchJob.mockImplementation(() => Promise.resolve(held()));
			try {
				renderComponent(Page);
				await fireEvent.click(await screen.findByRole('button', { name: 'Search instead' }));
				await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument());
			} finally {
				mockFetchJob.mockImplementation(original!);
			}
		});

		it('a guest sees the banner without its buttons', async () => {
			const original = mockFetchJob.getMockImplementation();
			mockFetchJob.mockImplementation(() => Promise.resolve(held()));
			const auth = authStore as unknown as { __setRole: (r: string | null) => void };
			auth.__setRole('guest');
			try {
				renderComponent(Page);
				expect(await screen.findByTestId('identity-suggestion')).toBeInTheDocument();
				expect(screen.queryByRole('button', { name: 'Use this title' })).toBeNull();
			} finally {
				auth.__setRole('admin');
				mockFetchJob.mockImplementation(original!);
			}
		});
	});

	describe('TV episode matching', () => {
		afterEach(() => {
			(authStore as unknown as { __setRole: (r: string | null) => void }).__setRole('admin');
			vi.mocked(fetchIdentity).mockImplementation(() => new Promise(() => {}));
		});

		const tvJob = ({ tracks = [], ...job }: Partial<JobView> & { tracks?: TrackView[] } = {}) => ({
			...createJobDetail({ tracks }),
			job: createJob({
				id: 'job_42',
				media_type: 'tv',
				disc_type: 'bluray',
				has_series: true,
				status: 'ripped',
				...job
			})
		});

		it("shows the episode step in a TV job's Identity panel", async () => {
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			await fireEvent.click(await screen.findByTestId('identity-toggle'));
			expect(screen.getByTestId('identity-step-episodes')).toBeInTheDocument();
			expect(screen.getByTestId('identity-step-position')).toHaveTextContent('Season and disc');
		});

		it('puts the Movie | TV switch, as one control, in the Identity panel bar', async () => {
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			const toggle = await screen.findByTestId('identity-toggle');
			const group = screen.getByRole('radiogroup', { name: 'Media type' });
			expect(group).toContainElement(screen.getByRole('radio', { name: 'Movie' }));
			expect(group).toContainElement(screen.getByRole('radio', { name: 'TV' }));
			expect(toggle.parentElement).toContainElement(group);
		});

		it('starts with the Identity panel closed', async () => {
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			expect(await screen.findByTestId('identity-toggle')).toBeInTheDocument();
			expect(screen.queryByTestId('identity-step-episodes')).not.toBeInTheDocument();
		});

		it('has no episode step for a movie job', async () => {
			mockFetchJob.mockResolvedValue(tvJob({ media_type: 'movie', has_series: false }));
			renderComponent(Page);
			await fireEvent.click(await screen.findByTestId('identity-toggle'));
			expect(screen.getByTestId('identity-step-position')).toHaveTextContent('Disc');
			expect(screen.queryByTestId('identity-step-episodes')).not.toBeInTheDocument();
		});

		it('the header switch flips a movie to TV and opens episode matching', async () => {
			// First load is the movie; the refresh after the flip returns the TV job.
			mockFetchJob.mockResolvedValueOnce(tvJob({ media_type: 'movie', has_series: false }));
			mockFetchJob.mockResolvedValue(tvJob());
			vi.mocked(setJobMediaType).mockResolvedValue(createJob({ id: 'job_42', media_type: 'tv' }));
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'TV' }));
			expect(setJobMediaType).toHaveBeenCalledWith('job_42', 'tv');
			await waitFor(() => expect(screen.getByTestId('identity-step-episodes')).toBeInTheDocument());
		});

		it('shows matching after the flip until job.identity_updated arrives for the job', async () => {
			mockFetchJob.mockResolvedValueOnce(tvJob({ media_type: 'movie', has_series: false }));
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'TV' }));
			expect(await screen.findByText('Matching episodes...')).toBeInTheDocument();
			// The page awaits the panel's reload before clearing, so the identity must load.
			vi.mocked(fetchIdentity).mockResolvedValue({ sources: {}, pin: null } as unknown as IdentityView);
			const identityCalls = vi.mocked(fetchIdentity).mock.calls.length;
			// Another job's identity update leaves it matching.
			fireRipperEvent('job_other', 'job.identity_updated');
			expect(screen.getByText('Matching episodes...')).toBeInTheDocument();
			// The resolve's own event refreshes the job but the stage is still running.
			const fetches = mockFetchJob.mock.calls.length;
			fireRipperEvent('job_42', 'rip.identify_resolved');
			await waitFor(() => expect(mockFetchJob.mock.calls.length).toBeGreaterThan(fetches));
			await waitFor(() => expect(vi.mocked(fetchIdentity).mock.calls.length).toBeGreaterThan(identityCalls));
			// Let the refresh fully settle before checking the state stuck.
			await new Promise((r) => setTimeout(r, 50));
			expect(screen.getByText('Matching episodes...')).toBeInTheDocument();
			fireRipperEvent('job_42', 'job.identity_updated');
			await waitFor(() => expect(screen.queryByText('Matching episodes...')).not.toBeInTheDocument());
			expect(vi.mocked(fetchIdentity).mock.calls.length).toBeGreaterThan(identityCalls);
		});

		it('clears matching after a bounded timeout when no event arrives', async () => {
			vi.useFakeTimers({ shouldAdvanceTime: true });
			try {
				mockFetchJob.mockResolvedValueOnce(tvJob({ media_type: 'movie', has_series: false }));
				mockFetchJob.mockResolvedValue(tvJob());
				renderComponent(Page);
				await fireEvent.click(await screen.findByRole('radio', { name: 'TV' }));
				expect(await screen.findByText('Matching episodes...')).toBeInTheDocument();
				await vi.advanceTimersByTimeAsync(60_000);
				await waitFor(() => expect(screen.queryByText('Matching episodes...')).not.toBeInTheDocument());
			} finally {
				vi.useRealTimers();
			}
		});

		it('keeps the type and shows an alert when the switch fails', async () => {
			mockFetchJob.mockResolvedValue(tvJob({ media_type: 'movie', has_series: false }));
			vi.mocked(setJobMediaType).mockRejectedValueOnce(new Error('409 Conflict'));
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'TV' }));
			expect(await screen.findByRole('alert')).toHaveTextContent('409 Conflict');
			expect(screen.getByRole('radio', { name: 'TV' })).toHaveAttribute('aria-checked', 'false');
			expect(screen.getByRole('radio', { name: 'Movie' })).toHaveAttribute('aria-checked', 'true');
			expect(screen.queryByTestId('identity-step-episodes')).not.toBeInTheDocument();
		});

		it('asks before switching a job with hand-set episodes to Movie', async () => {
			const tracks = [createTrack({ id: 'trk_1', identity_provenance: { episode_number: 'manual' } })];
			mockFetchJob.mockResolvedValue(tvJob({ tracks }));
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'Movie' }));
			expect(setJobMediaType).not.toHaveBeenCalled();
			expect(screen.getByText('1 track has episodes you set by hand. Switch to Movie anyway?')).toBeInTheDocument();
			await fireEvent.click(screen.getByRole('button', { name: 'Switch to Movie' }));
			await waitFor(() => expect(setJobMediaType).toHaveBeenCalledWith('job_42', 'movie'));
		});

		it('pluralises the confirm message for several hand-set tracks', async () => {
			const tracks = [
				createTrack({ id: 'trk_1', identity_provenance: { episode_number: 'manual' } }),
				createTrack({ id: 'trk_2', identity_provenance: { role: 'manual' } }),
				createTrack({ id: 'trk_3', identity_provenance: { episode_number: 'auto' } })
			];
			mockFetchJob.mockResolvedValue(tvJob({ tracks }));
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'Movie' }));
			expect(screen.getByText('2 tracks have episodes you set by hand. Switch to Movie anyway?')).toBeInTheDocument();
		});

		it('switches straight to Movie when no episodes were set by hand', async () => {
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			await fireEvent.click(await screen.findByRole('radio', { name: 'Movie' }));
			await waitFor(() => expect(setJobMediaType).toHaveBeenCalledWith('job_42', 'movie'));
		});

		it('guests see the type as text, not a switch, and can still open the episode step', async () => {
			(authStore as unknown as { __setRole: (r: string | null) => void }).__setRole('guest');
			mockFetchJob.mockResolvedValue(tvJob());
			renderComponent(Page);
			await fireEvent.click(await screen.findByTestId('identity-toggle'));
			expect(screen.getByTestId('identity-step-episodes')).toBeInTheDocument();
			expect(screen.queryByTestId('identity-step-position')).not.toBeInTheDocument();
			expect(screen.queryByTestId('identify-manual')).not.toBeInTheDocument();
			expect(screen.queryByRole('radiogroup', { name: 'Media type' })).not.toBeInTheDocument();
			expect(screen.getByTestId('media-type-text')).toHaveTextContent('TV');
			expect(screen.getByTestId('media-type-text')).toHaveClass('badge');
		});
	});
});
