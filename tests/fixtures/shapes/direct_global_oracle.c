/* Independent dense global-step oracle; production uses packed scaled LDL. */
#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "grcustomeditpreserve.h"
#include "grcustomeditshape.c"
#include "grcustomeditpreserve.inc"

static double max_abs(double a, double b) { return fabs(a)>fabs(b)?fabs(a):fabs(b); }
static void gaussian(double a[64][64], double b[64], double x[64], int n)
{
    int i,j,k,pivot;
    for(i=0;i<n;++i) {
        pivot=i;
        for(j=i+1;j<n;++j)if(fabs(a[j][i])>fabs(a[pivot][i]))pivot=j;
        assert(fabs(a[pivot][i])>0);
        if(pivot!=i) {
            for(k=i;k<n;++k){double t=a[i][k];a[i][k]=a[pivot][k];a[pivot][k]=t;}
            {double t=b[i];b[i]=b[pivot];b[pivot]=t;}
        }
        for(j=i+1;j<n;++j) {
            double ratio=a[j][i]/a[i][i];
            for(k=i;k<n;++k)a[j][k]-=ratio*a[i][k];
            b[j]-=ratio*b[i];
        }
    }
    for(i=n-1;i>=0;--i) {
        double value=b[i];
        for(j=i+1;j<n;++j)value-=a[i][j]*x[j];
        x[i]=value/a[i][i];
    }
}
static void check(const GrCustomEditShape* rest,int variant)
{
    static double A[64][64],T[64][64],H[64][64],elimination[64][64];
    static double base[64],b[64],right[64],exact[64],actual[64],iterated[64];
    GrCustomPreserveEdge edges[GRCEP_MAX_EDGES];
    unsigned char fixed[64],seen[64];
    float p[64][2],q[64][2],old[64][2],rhs[64][2],diagonal[64],denominator[64];
    int pairs[64],i,j,k,e,dim,n,count=rest->point_count,edge_count;
    int point=variant%8==0?63:4+(variant*7)%(count-4);
    int mirror=variant&1?grcep_mirror(rest,point):-1;
    float mx=variant&2?.01f:variant&4?10000:171;
    float my=variant&8?10000:variant&16?.01f:50;
    float dx=.002f*mx,dy=.003f*my;
    memset(A,0,sizeof(A));
    for(i=0;i<count;++i) {
        p[i][0]=rest->points[i].target_x*mx;p[i][1]=rest->points[i].target_y*my;
        q[i][0]=old[i][0]=p[i][0];q[i][1]=old[i][1]=p[i][1];
        fixed[i]=variant%4==0?0:variant%4==1?1:variant%4==2?(i%3==0):(i<4);
        pairs[i]=grcep_mirror(rest,i);
        assert(pairs[i]>=0 && grcep_mirror(rest,pairs[i])==i);
    }
    edge_count=grcep_edges(rest,p,edges,diagonal);assert(edge_count);
    for(i=0;i<count;++i) {
        /* All positive tethers cover the conditioning range used by ARAP. */
        float tether=diagonal[i]*(.0025f+.5f*(i%5)/4);
        denominator[i]=diagonal[i]+tether;A[i][i]=denominator[i];
        rhs[i][0]=tether*p[i][0];rhs[i][1]=tether*p[i][1];
    }
    for(e=0;e<edge_count;++e) {
        int a=edges[e].a,bindex=edges[e].b;
        float c=(float)cos((variant+e)*.017),s=(float)sin((variant+e)*.017);
        float x=p[a][0]-p[bindex][0],y=p[a][1]-p[bindex][1];
        float rx=edges[e].weight*(c*x-s*y),ry=edges[e].weight*(s*x+c*y);
        A[a][bindex]-=edges[e].weight;A[bindex][a]-=edges[e].weight;
        rhs[a][0]+=rx;rhs[a][1]+=ry;rhs[bindex][0]-=rx;rhs[bindex][1]-=ry;
    }
    grcep_constraints(q,p,point,mirror,dx,dy,fixed,count);
    grcep_constraints(old,p,point,mirror,dx,dy,fixed,count);
    assert(grcep_direct_factor(rest,point,mirror,0,mx,my,fixed,pairs,edges,edge_count,denominator,p));
    assert(grcep_direct_solve(q,p,rhs,count));
    /* Frozen twelve-sweep comparator is only an energy baseline, not authority
     * for the constrained minimum when paired rest weights are asymmetric. */
    for(k=0;k<12;++k) {
        for(j=0;j<count;++j) {
            float x,y;i=k&1?count-1-j:j;
            if(fixed[i]||i==point||i==mirror)continue;
            x=rhs[i][0];y=rhs[i][1];
            for(e=0;e<edge_count;++e) {
                int other=edges[e].a==i?edges[e].b:edges[e].b==i?edges[e].a:-1;
                if(other<0)continue;
                x+=edges[e].weight*old[other][0];y+=edges[e].weight*old[other][1];
            }
            old[i][0]=x/denominator[i];old[i][1]=y/denominator[i];
        }
        if(mirror>=0)grcep_symmetry(old,p,pairs,fixed,count);
        grcep_constraints(old,p,point,mirror,dx,dy,fixed,0);
    }
    for(dim=0;dim<2;++dim) {
        double gap=0,oldgap=0,scale=0,residual=0,rhs_scale=0;
        memset(T,0,sizeof(T));memset(seen,0,sizeof(seen));n=0;
        for(i=0;i<count;++i) {
            int pair=mirror>=0?pairs[i]:-1;
            if(seen[i]||fixed[i]||i==point||i==mirror||(dim==0&&pair==i))continue;
            T[i][n]=1;seen[i]=1;
            if(pair>i&&!fixed[pair]&&pair!=point&&pair!=mirror) {
                T[pair][n]=dim==0?-1:1;seen[pair]=1;
            }
            ++n;
        }
        for(i=0;i<count;++i) {
            base[i]=mirror>=0||fixed[i]?p[i][dim]:0;
            if(i==point)base[i]=(float)(p[i][dim]+(dim?dy:mirror==point?0:dx));
            else if(i==mirror)base[i]=(float)(p[i][dim]+(dim?dy:-dx));
            if(fixed[i]||i==point||i==mirror)assert(q[i][dim]==(float)base[i]);
        }
        for(i=0;i<n;++i) {
            double multiplicity=0;actual[i]=iterated[i]=b[i]=0;
            for(j=0;j<count;++j)if(T[j][i]) {
                double value=rhs[j][dim];
                for(k=0;k<count;++k)value-=A[j][k]*base[k];
                b[i]+=T[j][i]*value;
                actual[i]+=T[j][i]*(q[j][dim]-base[j]);
                iterated[i]+=T[j][i]*(old[j][dim]-base[j]);
                multiplicity+=T[j][i]*T[j][i];
            }
            actual[i]/=multiplicity;iterated[i]/=multiplicity;
            for(j=0;j<n;++j) {
                double value=0;int u,v;
                for(u=0;u<count;++u)if(T[u][i])for(v=0;v<count;++v)if(T[v][j])value+=T[u][i]*A[u][v]*T[v][j];
                H[i][j]=elimination[i][j]=value;
            }
            right[i]=b[i];
        }
        gaussian(elimination,right,exact,n);
        for(i=0;i<n;++i) {
            double r=-b[i],magnitude=fabs(b[i]);
            for(j=0;j<n;++j) {
                double ei=actual[i]-exact[i],ej=actual[j]-exact[j];
                gap+=ei*H[i][j]*ej;
                oldgap+=(iterated[i]-exact[i])*H[i][j]*(iterated[j]-exact[j]);
                r+=H[i][j]*actual[j];magnitude+=fabs(H[i][j]*actual[j]);
            }
            for(j=0;j<count;++j)if(T[j][i])for(k=0;k<count;++k) {
                magnitude+=fabs(T[j][i]*A[j][k]*base[k]);
                scale+=fabs(A[j][k])*(fabs(base[j])+fabs(q[j][dim]))*(fabs(base[k])+fabs(q[k][dim]));
            }
            residual=max_abs(residual,r);rhs_scale=max_abs(rhs_scale,magnitude);
        }
        assert(residual<=2e-6*rhs_scale+1e-12);
        assert(gap<=oldgap+32*FLT_EPSILON*FLT_EPSILON*scale+1e-14);
    }
}
int main(void)
{
    GrCustomEditShape rest;int i,j,n,round;
    grCustomEditShapeInit(&rest);
    for(i=1;i<=10;i++)for(j=1;j<=6;j++)assert(grCustomEditShapeEnsureSource(&rest,j/7.f,i/11.f,&n)==1);
    assert(rest.point_count==64);
    for(round=0;round<3;round++) {
        if(round==1)for(i=0;i<rest.point_count;i++) {
            rest.points[i].target_x=1.1f*rest.points[i].source_x+.1f*rest.points[i].source_y+.2f;
            rest.points[i].target_y=.9f*rest.points[i].source_y-.1f;
        }
        if(round==2)for(i=0;i<rest.triangle_count/2;i++) {
            GrCustomEditShapeTriangle t=rest.triangles[i];rest.triangles[i]=rest.triangles[rest.triangle_count-i-1];rest.triangles[rest.triangle_count-i-1]=t;
        }
        for(i=0;i<40;i++)check(&rest,i);
    }
    printf("120 dense-reference cases; prepared storage %lu bytes\n",(unsigned long)sizeof(grcep_direct_cache));
    return 0;
}
