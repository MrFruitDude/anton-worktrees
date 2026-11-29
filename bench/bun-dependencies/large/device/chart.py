"""Compare first-pass physical allocation and virtual device I/O in eight guests."""
import json
from pathlib import Path
from statistics import mean

import matplotlib.pyplot as plt

HERE=Path(__file__).resolve().parent
data = [json.loads((HERE / name).read_text()) for name in ('results.json','warm-results.json')]
assert all(r['status']=='COMPLETE' and len(r['runs']) == 4 for r in data)
fig, axes=plt.subplots(1,3,figsize=(11,3.9))
fig.subplots_adjust(left=.06,right=.985,bottom=.24,top=.68,wspace=.42)
fig.text(.06,.91,'Sharing two matching Bun dependencies on Linux',fontsize=20,weight='bold')
fig.text(.06,.81,'Each file holds 63.06 MiB. The Btrfs volume already uses zstd compression.',fontsize=11,color='#424a51')
colors=['#71808e','#007c77']
for ax,(label,kind) in zip(axes, [('Disk retained','space'),('Device reads','read_bytes'),('Device writes','write_bytes')]):
    for i,md in enumerate(data):
        for j,arm in enumerate(('baseline','candidate')):
            rows=[r for r in md['runs'] if r['arm']==arm]
            vals=[(r['allocation']['after_maintenance']['total'] if kind=='space' else
                   r['phases']['setup_through_maintenance_remount']['vdb'][kind])/2**20 for r in rows]
            pos=i+(.19 if j else -.19)
            val=mean(vals)
            ax.bar(pos,val,width=.34,color=colors[j])
            ax.text(pos,val+2.1, f'{val:.1f}',ha='center',fontsize=10)
    ax.set_ylim(0,90)
    ax.set_xticks([0,1],['Cold','After install'])
    ax.set_title(label+' (MiB)',fontsize=12,loc='left',weight='bold')
    ax.tick_params(length=0)
    ax.grid(axis='y',alpha=.14);ax.set_axisbelow(True)
    ax.spines[:].set_visible(False)
from matplotlib.patches import Patch
fig.legend([Patch(color=c) for c in colors],['Released alpha.4','Large-file worker'],
           loc='lower left',bbox_to_anchor=(.055,.06),ncol=2,frameon=False)
fig.text(.06,.035,'Means of two trial orders. Device totals include fixture installation, maintenance and the final remount.',fontsize=9,color='#454c55')
fig.savefig(HERE/'comparison.png',dpi=160,facecolor='white')
