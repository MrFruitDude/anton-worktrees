"""Render first-build and preload costs from the six packaged T3 triplets."""
import json
from pathlib import Path
from statistics import median
from matplotlib import pyplot as plt

here = Path(__file__).resolve().parent
data = json.loads((here / 'linux-result.json').read_text())
assert data['state'] == 'complete' and len(data['triplets']) == 6
trials = [{a['arm']: a for a in group['arms']} for group in data['triplets']]


def latency(arm):
    return arm['terminal']['samples'][0]['command_to_marker_ms']


fig, (left, right) = plt.subplots(1, 2, figsize=(10.6, 4.5), gridspec_kw={'width_ratios':[1.15, 1]})
fig.subplots_adjust(left=.16, right=.94, top=.73, bottom=.24, wspace=.55)
fig.suptitle("A Rust build in T3’s terminal", x=.035, y=.98, ha='left',
             fontweight='bold', color='#172F36', fontsize=17)
fig.text(.035, .86, '72 verified builds across 18 disposable Linux profiles. Each point below is a first build.', fontsize=10)
labels = ['Native files', 'Read on demand', 'Pages preloaded']
colors = ['#6A7E83', '#476C79', '#007462']
for i, (key, color) in enumerate(zip(('native', 'on-demand', 'primed'), colors)):
    values = [latency(t[key]) for t in trials]
    left.scatter(values, [i + j/45 - .055 for j in range(6)], color=color, alpha=.5, s=20)
    left.scatter(median(values), i, color=color, marker='|', linewidths=2.7, s=330)
    left.text(median(values), i-.24, f'{median(values):.0f} ms', ha='center', va='center', fontsize=9, color=color)
left.set_yticks(range(3), labels)
left.set_ylim(2.55, -.6)
left.set_xlim(0, 550)
left.set_title('Time from command to output', loc='left', fontsize=11, fontweight='bold', pad=11)
left.set_xlabel('Milliseconds, with medians marked')

deltas = [latency(t['primed']) + t['primed']['priming']['wall_ms'] - latency(t['on-demand']) for t in trials]
assert sum(value < 0 for value in deltas) == 3
right.axvline(0, color='#7B888A', lw=.9)
right.barh(range(6), deltas, color=['#007462' if v < 0 else '#AD6441' for v in deltas], height=.58)
right.set_yticks(range(6), [f'Pair {i+1}' for i in range(6)])
right.invert_yaxis()
right.set_xlim(-100, 100)
right.set_xticks([-100,-50,0,50,100], ['−100','−50','0','+50','+100'])
right.set_xlabel('Milliseconds, including preload time')
right.set_title('Preloaded minus on demand', loc='left', fontsize=11, fontweight='bold', pad=11)
for ax in (left, right):
    ax.tick_params(axis='y', length=0, labelsize=9)
    ax.tick_params(axis='x', labelsize=8, colors='#475F65')
    ax.spines[['top','left','right']].set_visible(False)
    ax.spines['bottom'].set_color('#AFBABB')
fig.text(.035,.07,'Preloading moved 5.90 MB of reads ahead of the compiler. Including that work, three of six builds finished sooner.',fontsize=9)
fig.text(.035,.018,'T3 nightly .5345. Mount setup and profile reopening were timed separately. A fresh mount can still have a warm backing file.',fontsize=8,color='#50656A')
fig.savefig(here/'terminal-builds.png', dpi=155)
