"""Plot the archive work done for four verified, separately writable T3 worktrees."""
import argparse
import json
from pathlib import Path
from statistics import median
import matplotlib.pyplot as plt

parser = argparse.ArgumentParser()
here = Path(__file__).resolve().parent
parser.add_argument('input', nargs='?', type=Path, default=here / 'result.json')
args = parser.parse_args()
result = json.loads(args.input.read_text())
assert result['state'] == 'complete' and len(result['pairs']) == 4
modes = {key: [arm for p in result['pairs'] for arm in p['arms'] if arm['mode'] == key]
         for key in ('off','on')}
assert all(len(series)==4 for series in modes.values())
fig, (left,right) = plt.subplots(1,2,figsize=(9.4,4))
fig.subplots_adjust(left=.085,right=.96,top=.71,bottom=.25,wspace=.3)
fig.suptitle("Reading one Rust library from four T3 worktrees",x=.025,y=.99,ha='left',
             fontsize=16,fontweight='bold',color='#19383D')
fig.text(.025,.84,"32 builds in eight fresh profiles, with four independent copies of the library per profile.",fontsize=10)
for key,color,label in [('off','#67848A','Cache off'),('on','#007462','Cache on')]:
    arms = modes[key]
    xs = [j+1 for j in range(4)]
    values = [median(a['samples'][j]['counters']['archive_stored_bytes']/1e6 for a in arms) for j in range(4)]
    left.plot(xs,values,color=color,marker='o',label=label)
    elapsed = [median(a['samples'][j]['terminal']['samples'][0]['compiler_shell_ms'] for a in arms) for j in range(4)]
    right.plot(xs,elapsed,color=color,marker='o')
for ax,title in [(left,'Data read from the archive, MB'),(right,'Median compile and link, ms')]:
    ax.set_title(title,loc='left',fontsize=11,fontweight='bold')
    ax.set_xticks(xs)
    ax.set_xlabel('Worktree in build order')
    ax.set_ylim(bottom=-.07 if ax is left else 0)
    ax.grid(axis='y',alpha=.17)
    ax.spines[['top','right']].set_visible(False)
left.legend(frameon=False,loc='best',fontsize=8)
fig.text(.025,.055,'The optional cache holds decoded data in the mount process. Archive reads are bytes requested from its backing file.',fontsize=8.5,color='#425B60')
fig.savefig(here/'block-cache.png',dpi=165)
