"""Plot allocated device bytes above the remounted empty Btrfs volume."""
import json
from pathlib import Path
from statistics import mean

import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
runs = json.loads((root / 'results.json').read_bytes())['runs']
assert len(runs)==4 and all(r['verified'] and r['manifests']==runs[0]['manifests'] for r in runs)
fig,ax=plt.subplots(figsize=(8,3.5))
for y,(arm,phase,label) in enumerate([('plain','stock','Stock Git'),('plain','managed','Git + Anton'),
                                    ('zstd','stock','Git + Btrfs zstd'),('zstd','managed','Git + Btrfs zstd + Anton')]):
    values=[(sum(r['allocation'][phase].values())-sum(r['allocation']['empty'].values()))/1e6
            for r in runs if r['arm']==arm]
    bar=ax.barh(y,mean(values),height=.54,color='#007968' if phase=='managed' else '#929eaa')
    ax.text(mean(values)+22,y,f'{mean(values):,.0f} MB',va='center',fontsize=10)
ax.set_yticks(range(4),['Stock Git','Git + Anton','Git + Btrfs zstd','Git + Btrfs zstd + Anton'])
ax.set_xlim(0,2260);ax.invert_yaxis();ax.tick_params(length=0);ax.set_xticks([]);ax.spines[:].set_visible(False)
ax.set_title('13 public T3 checkouts on private Btrfs volumes',loc='left',pad=12,weight='bold')
fig.text(.05,.035,'Mean of two runs per configuration. Includes Git catalog, worker state and filesystem metadata.',fontsize=9)
fig.subplots_adjust(left=.28,right=.97,bottom=.16,top=.84)
fig.savefig(root/'storage.png',dpi=160,bbox_inches='tight')
