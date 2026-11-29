"""Build the before/after chart from the completed APFS comparisons."""
import json
from pathlib import Path
from statistics import mean, median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE=Path(__file__).resolve().parent

def read(name,rows):
    raw=json.loads((HERE/"results"/(name+".json")).read_text())
    assert raw["state"]=="COMPLETE"
    return raw[rows]

def panel(ax,title,unit,labels,values,colors,digits):
    bars=ax.barh(range(len(values)),values,color=colors,height=.56)
    ax.set_yticks(range(len(labels)),labels)
    ax.invert_yaxis()
    ax.set_title(title,loc="left",weight="bold",fontsize=13,pad=9)
    ax.set_xlabel(unit,loc="left",fontsize=9,color="#52616b")
    ax.set_xlim(0,max(values)*1.26)
    ax.set_axisbelow(True)
    ax.grid(axis="x",alpha=.16)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0)
    for bar,value in zip(bars,values):
        ax.text(value+max(values)*.02,bar.get_y()+bar.get_height()/2,
                f"{value:,.{digits}f}",va="center",fontsize=10,weight="bold")

def main():
    device=read("direct-pairs","trials")
    app=read("application-volume","profiles")
    hand=read("handoff","profiles")
    latency=read("corrected","profiles")
    plain="#7a8790";blue="#08758c";gold="#a65016"
    fig,axs=plt.subplots(2,2,figsize=(11,6.8))
    fig.subplots_adjust(left=.15,right=.98,top=.84,bottom=.12,hspace=.84,wspace=.52)
    fig.suptitle("T3 checkout cache on APFS",x=.05,y=.98,ha="left",fontsize=21,weight="bold")
    fig.text(.05,.915,"6,001 tracked files  |  Comparing the native T3 cache with Rust prototypes",fontsize=11,color="#52616b")
    panel(axs[0,0],"Two private cache files","Retained KiB · 6 images per arm",
          ["Plain","Direct write"],[median(r["delta_bytes"]/1024 for r in device if r["arm"]==a) for a in ("plain","direct")],[plain,blue],0)
    panel(axs[0,1],"Four complete worktrees","Retained MiB · mean of 2 private images per arm",
          ["Native T3","Direct write"],[mean((r["whole_volume"]["after_checkouts_and_caches"]-r["whole_volume"]["empty"])/2**20 for r in app if r["arm"]==a) for a in ("native","direct")],[plain,blue],2)
    panel(axs[1,0],"Server CPU during cache restore","CPU ms · median of 12 hits per arm",
          ["Native T3","Batched + direct"],[median(sum(e["cpu"].values())/1000 for r in latency if r["arm"]==a for e in r["phases"]) for a in ("native","direct")],[plain,blue],0)
    panel(axs[1,1],"Checkout, first read and Git status","Elapsed ms · median of 12 hits per arm",
          ["Native T3","Early index"],[median(c["ms"]+c["first_file_ms"]+c["first_status_ms"] for r in hand if r["arm"]==a for c in r["creates"][1:]) for a in ("native","retained")],[plain,gold],0)
    fig.savefig(HERE/"comparison.png",dpi=170,facecolor="white")
    plt.close(fig)

if __name__=="__main__":
    main()
