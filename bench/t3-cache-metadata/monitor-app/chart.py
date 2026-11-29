"""Render the paired T3 checkout and APFS device observations."""
import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

HERE = Path(__file__).resolve().parent
app = json.loads((HERE / 'witness-results.json').read_text())
device = json.loads((HERE / 'device-results.json').read_text())
assert len(app['sessions']) == 4 and device['state'] == 'COMPLETE'


def records(arm):
    return [row['rows'] for row in app['sessions'] if row['arm'] == arm]


def measure(arm, metric):
    profiles = records(arm)
    if metric == 'request':
        return [rows[1]['checkout_ms'] for rows in profiles]
    if metric == 'first status':
        return [rows[1]['combined_ms'] for rows in profiles]
    if metric == 'ready':
        return [rows[0]['cache_ready_from_miss_ms'] for rows in profiles]
    return [r['device_io']['read_bytes'] / 2**20 for r in device['arms'] if r['arm'] == arm]


fig, axes = plt.subplots(2, 2, figsize=(10, 6.4))
fig.patch.set_facecolor('#ffffff')
fig.subplots_adjust(left=.13, right=.94, top=.79, bottom=.13, wspace=.52, hspace=.70)
fig.text(.06, .935, 'Can a verified worktree open faster?', fontsize=22, fontweight='bold')
fig.text(.06, .88, '6,001 T3 source files on APFS with Git’s file monitor enabled', fontsize=12, color='#454c55')
for ax, (metric, title, unit) in zip(axes.flat, [
        ('request', 'Repeat checkout request', 'ms'),
        ('first status', 'Repeat checkout + first clean Git status', 'ms'),
        ('ready', 'Cold request until cache ready', 'ms'),
        ('reads', 'Virtual disk reads through verification', 'MiB')]):
    largest = 0
    for i, (arm, color) in enumerate((('native','#71808e'),('witness','#007c77'))):
        values = measure(arm, metric)
        center = median(values)
        largest = max(largest, *values)
        ax.barh(i, center, color=color, height=.43)
        ax.scatter(values,[i]*len(values),edgecolor='white',color='#142b3a',s=32,linewidth=.7,zorder=3)
        ax.text(.99, i, f'{center:,.0f}', transform=ax.get_yaxis_transform(),
                ha='right', va='center', fontsize=10)
    ax.set_yticks([0,1],['T3 cache','Prototype'])
    ax.set_ylim(1.55,-.65)
    ax.set_xlim(0,largest*1.34)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4,integer=True))
    ax.set_xlabel(unit,fontsize=9)
    ax.tick_params(length=0)
    ax.grid(axis='x',alpha=.12); ax.set_axisbelow(True)
    ax.spines[:].set_visible(False)
    ax.set_title(title,loc='left',fontsize=11,fontweight='bold')
fig.text(.06,.035,'Bars and labels show medians. Dots show both trial orders. Timings use a Mac mini. Device reads use fresh MacBook disk images.',fontsize=9,color='#454c55')
fig.savefig(HERE / 'comparison.png',dpi=160,facecolor='white')
