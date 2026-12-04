---
published: 2026-08-23T05:59:37Z
source: medium
medium_url: https://blog.stackademic.com/how-github-went-down-the-distributed-system-failure-behind-the-august-17-outage-a50124d491ca
summary: Tracing the cascading capacity failure across HAProxy flow limits, Istio sidecar concurrency, autoscaling, and client retry storms during GitHub's 7h47m outage.
---

# How GitHub Went Down: The Distributed-System Failure Behind the August 17 Outage

#distributed-systems #github #technology #high-level-design #programming

**Watch the video version if you like video explaination and not have premium: **[https://youtu.be/Lx3fsmDhXB8](https://youtu.be/Lx3fsmDhXB8)

On August 17, 2026, GitHub experienced a major outage that lasted **7 hours and 47 minutes**.

GitHub.com, APIs, Issues, Pull Requests, Actions, Git Operations, authentication, and Copilot were all affected. At the peak of the incident, GitHub reported approximately **20% error rates for web and API traffic**, while archive and raw-content downloads reached roughly **50% errors**.

At first glance, this sounds like another large-scale infrastructure outage.

But the root cause is much more interesting.

This wasn’t simply:

> “GitHub ran out of servers.”

It was a **capacity and scaling failure that cascaded through multiple layers of infrastructure**, followed by a retry storm that made recovery significantly harder.

The incident involved:

- Istio sidecar concurrency
- autoscaling
- network capacity
- HAProxy flow limits
- gateway authentication
- regional failover
- client retries
- GitHub Copilot

Let’s break down what actually happened.

### First, an important architecture clarification

Before discussing the outage, we need to understand where the different components fit.

GitHub has publicly documented its GLB architecture, including an L4 director layer and an HAProxy-based proxy tier.

A simplified view of the relevant architecture is:

```
INTERNET
                            │
                            ▼
                    GitHub Edge / GLB
                            │
                            ▼
                        HAProxy
                            │
                            ▼
                  Gateway / Backend
                            │
                            ▼
                    Kubernetes workload
                  ┌─────────────────────┐
                  │                     │
                  │  Istio / Envoy      │
                  │     sidecar         │
                  │          │          │
                  │          ▼          │
                  │     Application     │
                  │                     │
                  └─────────────────────┘
                            │
                            ▼
                    Other services
```

This diagram is intentionally simplified.

GitHub does **not** publicly document every hop in its current production topology, so it would be misleading to claim that every GitHub request follows exactly this path.

The important distinction is that **HAProxy and Istio have different roles**.

HAProxy belongs to GitHub’s load-balancing/proxy infrastructure.

Istio’s Envoy sidecar belongs to the service-mesh side of a particular workload.

The sidecar sits alongside the application inside the workload:

```
Kubernetes workload
┌─────────────────────────────┐
│                             │
│   Istio / Envoy             │
│   sidecar                   │
│        │                    │
│        ▼                    │
│   Application               │
│                             │
└─────────────────────────────┘
```

That distinction matters when understanding the outage.

### The first domino: traffic reached a new peak

According to GitHub, the outage began when traffic reached a new peak in the Central US environment.

Normally, this should be handled by autoscaling.

The basic idea is:

```
Traffic increases
       ↓
Workload gets busy
       ↓
Autoscaler detects load
       ↓
More capacity
       ↓
System continues serving traffic
```

But one of the critical infrastructure components didn’t scale correctly.

GitHub’s RCA says an **Istio sidecar pod reached its concurrency limit** and failed to autoscale correctly because of a misconfigured policy that watched the host service rather than the sidecar limits.

This is the key technical detail behind the outage.

### What does “sidecar reached its concurrency limit” actually mean?

An Istio sidecar is essentially a proxy running alongside an application.

Conceptually:

```
Kubernetes Pod
        ┌───────────────────────────┐
        │                           │
Request │  Istio / Envoy            │
───────►│       proxy               │
        │          │                │
        │          ▼                │
        │      Application          │
        │                           │
        └───────────────────────────┘
```

The proxy has finite resources.

One of the important limits is **concurrency**: how much work it can have in flight at once.

Once that boundary is reached, the proxy can’t simply accept unlimited additional work.

And this is where things get subtle.

The application itself doesn’t necessarily have to be CPU-bound.

You could have something like:

```
Application CPU:       40%
Application memory:    50%
```

```
Istio concurrency:    100%
```

From a traditional CPU-based autoscaling perspective, the workload might appear healthy.

But the actual bottleneck is the sidecar.

### RPS is not the same as concurrency

This distinction is crucial.

Suppose a service receives:

```
100 requests/sec
```

and each request takes:

```
100 ms
```

A rough estimate of concurrent work is:

```
100 × 0.1 = 10 concurrent requests
```

Now imagine the service becomes slow and requests take:

```
5 seconds
```

The same traffic rate becomes:

```
100 × 5 = 500 concurrent requests
```

The request rate didn’t increase.

But concurrency increased **50×**.

This is why a service can hit a concurrency limit even when its RPS doesn’t look extraordinary.

### So did one GitHub pod receive 10,000 requests per second?

No.

The GitHub RCA does **not** say that one pod received 10,000 RPS.

The large RPS numbers reported later in the incident refer primarily to the **Copilot Token Service retry storm**.

GitHub says that service normally handled approximately:

```
7–9K RPS
```

but later reached:

```
70–100K RPS
```

because of retry amplification.

That’s a separate phase of the incident. The initial failure was about a sidecar hitting a **concurrency boundary**.

### The autoscaling problem

Now we get to the actual configuration problem.

Imagine the workload:

```
┌───────────────────────────────┐
│ Pod                           │
│                               │
│ Application                   │
│ CPU: 40%                      │
│                               │
│ Istio / Envoy                 │
│ Concurrency: ██████████ 100%  │
└───────────────────────────────┘
```

The sidecar is full.

But the auto-scaling policy isn’t correctly watching that capacity boundary.

GitHub describes the problem as a policy that watched the **host service but not the sidecar limits**.

So the system effectively had:

```
Istio:
"Capacity exhausted."

Autoscaler:
"The metric I'm watching doesn't indicate that
I need to scale."
```

That is the core scaling mismatch.

### Why not simply remove the concurrency limit?

Because concurrency limits exist for a reason.

Without some form of protection, an overloaded proxy could accept more and more work:

```
Traffic
   ↓
Proxy
   ↓
More requests
   ↓
More memory
   ↓
More connections
   ↓
More queues
   ↓
Resource exhaustion
   ↓
Pod crashes
```

A concurrency limit can act as a safety boundary.

The problem is not necessarily:

> “There was a concurrency limit.”

The problem is:

> “The system’s scaling mechanism didn’t correctly account for that limit.”

That distinction is extremely important.

### From Istio saturation to network saturation

Once the affected infrastructure could no longer absorb traffic normally, capacity pressure spread.

GitHub says the immediate cause was **network saturation on load balancers in Central US due to a new traffic peak**.

The simplified chain is:

```
Traffic peak
     ↓
Istio sidecar reaches concurrency limit
     ↓
Autoscaling fails to respond correctly
     ↓
Insufficient capacity
     ↓
Requests become slower
     ↓
More active connections / flows
     ↓
Network capacity becomes saturated
```

This is an important distributed-systems pattern:

> Latency can become a capacity problem.

### Why latency can overload a load balancer

Consider a simplified example.

Suppose you have:

```
10,000 requests/sec
```

and average request latency is:

```
100 ms
```

Then:

```
10,000 × 0.1
≈ 1,000 concurrent requests
```

Now suppose latency increases to:

```
5 seconds
```

You get:

```
10,000 × 5
≈ 50,000 concurrent requests
```

The incoming RPS is exactly the same.

But there are now approximately **50× more requests in flight**.

That means more:

- connections
- flows
- memory
- queues
- sockets
- connection tracking

and ultimately more pressure on the infrastructure handling those connections.

### HAProxy enters the picture

GitHub’s public engineering material has documented HAProxy as part of its GLB proxy infrastructure.

In the August 17 RCA, GitHub specifically says that **four HAProxy nodes eventually exhausted their flow limits**.

So the failure propagated into the load-balancing layer:

```
Istio sidecar capacity
          ↓
      slower work
          ↓
    more active flows
          ↓
    network pressure
          ↓
       HAProxy
          ↓
    flow limit reached
```

This is an important distinction:

**HAProxy was not necessarily the original root cause. **It became another saturated resource in the failure chain.

### Why were four HAProxy nodes enough to cause widespread problems?

A distributed system can have enormous total capacity while still having individual nodes reach their own limits.

Imagine:

```
Central US
HAProxy #1     FULL
HAProxy #2     FULL
HAProxy #3     FULL
HAProxy #4     FULL
HAProxy #5     healthy
HAProxy #6     healthy
HAProxy #7     healthy
```

The overall fleet might still have capacity.

But if the affected nodes are carrying important traffic, their failure can affect a critical path.

GitHub says these HAProxy flow-limit failures degraded the **gateway authentication path**, causing widespread authentication latency and failures.

### Authentication turned a local problem into a platform problem

Authentication is not just one GitHub feature.

A large number of GitHub operations depend on it.

Conceptually:

```
                     Authentication
                           │
            ┌──────────────┼──────────────┐
            │              │              │
            ▼              ▼              ▼
          GitHub          API           Actions
            │              │              │
            ▼              ▼              ▼
         Issues       Pull Requests    Copilot
```

So once the gateway/authentication path became unhealthy, the blast radius expanded significantly.

GitHub reported impact to:

- Git Operations
- Webhooks
- APIs
- Issues
- Pull Requests
- Actions
- Pages
- Copilot
- SAML/OIDC authentication
- SCIM
- Team Sync

during the incident.

### The surprising recovery action

GitHub says that **pausing HAProxy on the affected nodes simultaneously produced immediate broad recovery**.

At first, that sounds counterintuitive.

Why would removing infrastructure improve availability?

Because the saturated nodes had become unhealthy capacity.

Conceptually:

```
Before              
               Load balancing
                      │
          ┌───────────┼───────────┐
          ▼           ▼           ▼
       HAProxy     HAProxy     HAProxy
          X           X           ✓
       saturated   saturated   healthy
```

Removing the saturated nodes allows the remaining infrastructure to handle traffic without those nodes continuing to contribute to the failure.

This is an important reliability principle:

> Sometimes the correct action is to remove unhealthy capacity from the traffic path.

### Most services recovered — but the incident wasn’t over

GitHub says most services recovered by approximately **16:36 UTC**.

Actions remained degraded until around **18:03 UTC**, and Copilot Token Service didn’t fully recover until around **21:02 UTC**.

Why?

Because a second failure mode appeared during recovery.

### Traffic was moved to Northern Virginia

GitHub moved some failing traffic from Central US to Northern Virginia.

Initially, that traffic could be served successfully.

That sounds like the standard regional-failover story:

```
Central US
    │
    X
    │
    ▼
Northern Virginia
    │
    ▼
Healthy capacity
```

But recovery traffic introduced another problem.

### The retry storm

Delayed replies from a single internal endpoint triggered a **latent retry bug in VS Code**.

A client might behave conceptually like this:

```
Request
   ↓
Delayed response
   ↓
Client assumes failure
   ↓
Retry
   ↓
Delayed response
   ↓
Retry
   ↓
Retry
```

Now multiply this behavior across a large number of clients.

The result is a feedback loop:

```
Failure
   ↓
Retry
   ↓
More traffic
   ↓
More latency
   ↓
More failures
   ↓
More retries
   ↺
```

This is a **retry storm**.

### Copilot traffic increased by roughly 10×

GitHub reports that Copilot Token Service traffic increased from approximately:

```
7–9K requests/sec
```

to:

```
70–100K requests/sec
```

during the retry storm.

That’s roughly a **10× amplification**.

And this is one of the biggest lessons from the incident.

When a service is already unhealthy, retries can become a traffic generator.

Instead of helping the system recover, clients can unintentionally prevent recovery.

### Why GitHub temporarily returned HTTP 403

GitHub used two important mitigations during this phase.

First, they reduced gateway retry behavior.

Second, they temporarily blocked inbound Copilot Token Service token requests at the load balancers with HTTP 403, then gradually ramped traffic back up per site.

Why reject requests?

Because they needed to break the retry loop.

Instead of:

```
failure
   ↓
retry
   ↓
failure
   ↓
retry
```

they wanted:

```
request
   ↓
explicit rejection
   ↓
client stops retrying
   ↓
traffic decreases
   ↓
service recovers
```

This is a form of **load shedding**.

When a system is overloaded, successfully serving every request may not be possible.

The priority becomes:

> Protect the remaining capacity so that the system can recover.

### Retries need to be part of capacity planning

Imagine a service receives:

```
10,000 RPS
```

If 20% of requests fail and clients retry once:

```
Original:   10,000
Retries:     2,000
------------------
Total:      12,000 RPS
```

The failure itself has increased traffic by 20%.

Now imagine multiple layers retry:

```
Client
   ↓ retry
Gateway
   ↓ retry
Service
   ↓ retry
Dependency
```

The amplification can become much larger.

That’s why production systems need things such as:

- exponential backoff
- jitter
- retry budgets
- retry limits
- deadlines
- circuit breakers
- rate limiting
- load shedding

GitHub says its post-incident work includes applying consistent retry limits, retry budgets, and variable timeouts across service-to-service interactions.

### The complete failure chain

Putting everything together:

```
TRAFFIC PEAK
                         │
                         ▼
              Istio sidecar reaches
                concurrency limit
                         │
                         ▼
              Autoscaling doesn't
              account for sidecar
                    capacity
                         │
                         ▼
                Capacity pressure
                         │
                         ▼
                 Network saturation
                    Central US
                         │
                         ▼
             HAProxy flow limits hit
                 on 4 nodes
                         │
                         ▼
               Gateway / Auth path
                    degraded
                         │
                         ▼
             Authentication latency
                    + failures
                         │
                         ▼
                      RETRIES
                         │
                         ▼
              Internal LB overload
```

Then during recovery:

```
CENTRAL US FAILURE
                       │
                       ▼
              Traffic moved to
              Northern Virginia
                       │
                       ▼
              Delayed response
                       │
                       ▼
              VS Code retry bug
                       │
                       ▼
                 Retry storm
                       │
                       ▼
             Copilot Token Service
               7–9K → 70–100K RPS
                       │
                       ▼
                More overload
                       │
                       ▼
             Recovery delayed
```

That is the most useful way to understand the incident.

### What GitHub says it is fixing

GitHub’s official RCA lists several concrete follow-up actions:

### 1. Fix autoscaling

Autoscaling policies are being corrected to account for **service-mesh sidecar concurrency and capacity**.

### 2. Audit Istio limits

GitHub is auditing Istio request, concurrency, and scaling limits across affected services.

### 3. Fix retry behavior

Retry limits and backoff behavior across gateways and clients are being reviewed. GitHub is also addressing the VS Code retry behavior that amplified Copilot traffic.

### 4. Improve load-balancer monitoring

GitHub says it is improving load-balancer capacity monitoring and regional failover safeguards.

### 5. Isolate critical systems

In its follow-up engineering post, GitHub says it is working to isolate critical systems and remove shared dependencies so that one failure is less likely to cascade into another.

### The deeper lesson

The obvious lesson is:

> “GitHub needed more capacity.

And GitHub itself acknowledges that capacity growth was a core issue. Its August 20 follow-up says the outage was fundamentally a capacity failure: critical components were not scaled before demand exceeded capacity.

But that’s only part of the story.

The deeper lesson is:

> You need to know every capacity boundary in your system and make sure your scaling, routing, and failure-handling mechanisms understand those boundaries

A production system doesn’t just have:

```
CPU
Memory
```

It also has:

```
Concurrency
Connections
Network bandwidth
Flow limits
Queues
File descriptors
Connection pools
Downstream capacity
Retry budgets
```

And every one of those can become the bottleneck.

### The most important lesson: failure should reduce load

This is perhaps the biggest SRE lesson from the incident.

A healthy system behaves like:

```
Traffic ↑
   ↓
Capacity ↑
   ↓
System remains healthy
```

A badly behaved overloaded system can look like:

```
Traffic ↑
   ↓
Capacity reached
   ↓
Latency ↑
   ↓
Requests timeout
   ↓
Retries ↑
   ↓
Traffic ↑↑
   ↓
Latency ↑↑
   ↓
More retries
   ↺
```

That’s a positive feedback loop.

A resilient system tries to break that loop:

```
Overload
   ↓
Load shedding
   ↓
Retries decrease
   ↓
Traffic decreases
   ↓
Healthy capacity recovers
```

That is why mechanisms such as **backoff, retry budgets, circuit breakers, rate limits, and load shedding** are so important.

### Final takeaway

The August 17 GitHub outage wasn’t caused by a single application server crashing.

It was a cascading capacity failure:

```
Traffic peak
      ↓
Istio sidecar concurrency limit
      ↓
Autoscaling mismatch
      ↓
Insufficient capacity
      ↓
Network saturation
      ↓
HAProxy flow exhaustion
      ↓
Gateway / authentication failures
      ↓
Retries
      ↓
More load
      ↓
Regional recovery
      ↓
VS Code retry bug
      ↓
Copilot retry storm
      ↓
70–100K RPS
      ↓
Recovery delayed
```

And that’s what makes this outage such a valuable distributed-systems case study.

**The hardest outages aren’t necessarily caused by one component completely failing. They’re caused when individually reasonable components interact badly under pressure.**

An Istio concurrency limit can be a reasonable safety mechanism.

Autoscaling can be a reasonable way to add capacity.

HAProxy flow limits can be a reasonable protection against resource exhaustion.

Retries can be a reasonable way to handle transient failures.

Regional failover can be a reasonable disaster-recovery strategy.

But put all of them together without accounting for their interactions, and a small capacity problem can become a cascading failure.

That’s the real story behind how GitHub went down.

### Sources

- Video version: https://youtu.be/Lx3fsmDhXB8
- GitHub Status — August 17, 2026 incident report: https://www.githubstatus.com/incidents/zkxwbgr0cnmx
- GitHub Blog — The August 17 outage, and the work ahead: https://github.blog/news-insights/company-news/the-august-17-outage-and-the-work-ahead/

[How GitHub Went Down: The Distributed-System Failure Behind the August 17 Outage](https://blog.stackademic.com/how-github-went-down-the-distributed-system-failure-behind-the-august-17-outage-a50124d491ca) was originally published in [Stackademic](https://blog.stackademic.com) on Medium, where people are continuing the conversation by highlighting and responding to this story.
