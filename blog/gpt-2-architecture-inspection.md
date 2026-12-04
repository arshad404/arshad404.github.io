---
published: 2026-11-16T03:01:18Z
source: medium
medium_url: https://blog.stackademic.com/gpt-2-architecture-inspection-parameter-tensors-decoder-blocks-and-weight-tying-f0fdcc06383f
---

# GPT-2 Architecture Inspection: Parameter Tensors, Decoder Blocks, and Weight Tying

#machine-learning #large-language-models #gpt #transformers #llm

Architecture diagrams had given me a high-level picture of GPT-2. I wanted to connect that picture to the actual model loaded in Python: where are its embeddings, what does a decoder block contain, and which arrays hold the learned numbers?

So I loaded the Hugging Face gpt2 checkpoint on my Mac and printed its named parameters. The output initially looked like a long list of implementation details. Following it in order turned out to be more useful than starting with the headline parameter count.

### Loading the model and printing its parameters

I used PyTorch and Hugging Face Transformers. To reproduce the inspection independently, create a Python environment and install the packages:

```
python3 -m venv .venv
source .venv/bin/activate
python -m pip install torch transformers
```

Use a Python version supported by the current packages. Save this as inspect_gpt2.py and run python inspect_gpt2.py. The first run needs an internet connection to download the checkpoint.

```
import torch
import transformers
from transformers import AutoModelForCausalLM

model = AutoModelForCausalLM.from_pretrained("gpt2")
model.eval()

print("PyTorch:", torch.__version__)
print("Transformers:", transformers.__version__)
print("Device:", next(model.parameters()).device)
print("Dtype:", next(model.parameters()).dtype)
print("Vocabulary:", model.config.vocab_size)
print("Blocks:", model.config.n_layer)
print("Hidden width:", model.config.n_embd)
print("Heads per block:", model.config.n_head)
print()

for name, parameter in model.named_parameters():
    print(f"{name:48} {str(tuple(parameter.shape)):18} "
          f"{parameter.numel():>12,}")

print("Distinct parameter tensors:", len(list(model.parameters())))
print("Scalar parameters:", sum(p.numel() for p in model.parameters()))
print("Parameter-data bytes:",
      sum(p.numel() * p.element_size() for p in model.parameters()))
```

On my Apple Silicon Mac, the model loaded on the **CPU in float32**. Apple’s MPS accelerator backend was available, but this code does not move the model to it. I was inspecting structure and storage, not benchmarking accelerator performance.

The configuration described GPT-2 small: **50,257 vocabulary entries, 12 decoder blocks, 768 hidden features, and 12 attention heads per block**. The hidden width is the number of features representing each token inside the blocks, not the prompt length.

The script prints each parameter’s name, shape and number of elements. It does not print all the learned values. model.eval() switches modules such as dropout to evaluation behaviour; it does not itself disable gradient recording. This script does not run a forward pass.

### The first two rows: tokens and positions

The parameter listing began with:

```
transformer.wte.weight    (50257, 768)    38,597,376
transformer.wpe.weight    (1024, 768)        786,432
```

These were the input embedding tables I had seen in architecture diagrams.

wte is the **token embedding table**. A token is a vocabulary unit represented by an integer ID. That ID selects one of the table's 50,257 rows, supplying a vector of 768 numbers. One lookup selects one row; it does not read the whole table.

The shape also explains the element count: 50,257 × 768 = 38,597,376. This is one **parameter tensor**—one array—containing more than 38 million learned scalar parameters. Counting arrays and counting the numbers inside them are different operations.

wpe is the **position embedding table**. It supplies another 768-number vector, selected by position. GPT-2 adds the token and position vectors element by element. Its 1,024 rows describe the configured position capacity, not the length of every input.

That distinction helped separate parameters from **activations**. The tables are learned parameters. The vectors assembled for a particular prompt are computed activations; they change with the input and do not appear as extra entries in named_parameters().

### Then the names started with h.0

After the embeddings, the output moved into a group of names sharing a prefix:

```
transformer.h.0.ln_1.weight          (768,)
transformer.h.0.ln_1.bias            (768,)
transformer.h.0.attn.c_attn.weight   (768, 2304)
transformer.h.0.attn.c_attn.bias     (2304,)
transformer.h.0.attn.c_proj.weight   (768, 768)
transformer.h.0.attn.c_proj.bias     (768,)
transformer.h.0.ln_2.weight          (768,)
transformer.h.0.ln_2.bias            (768,)
transformer.h.0.mlp.c_fc.weight      (768, 3072)
transformer.h.0.mlp.c_fc.bias        (3072,)
transformer.h.0.mlp.c_proj.weight    (3072, 768)
transformer.h.0.mlp.c_proj.bias      (768,)
```

**h.0 identifies the first decoder block.** The name is a module path: transformer contains a collection called h; entry 0 contains its own normalisation, attention and feed-forward modules. It is not attention head zero.

A block is a processing stage, not an array. It takes token representations, transforms them, and passes the result onwards. This first block has two main stages: attention combines information from allowed token positions, and a feed-forward network transforms features at each position.

The first two arrays, ln_1.weight and ln_1.bias, belong to **LayerNorm**. It normalises each token's features, then applies a learned scale and shift. Both arrays have one entry per feature. Here, a parameter named weight is a scale vector—not a matrix projection.

The next arrays belonged to attention. Before interpreting their larger shapes, I needed to make “weight plus bias” concrete.

### What the weight and bias arrays actually do

A projection calculates learned weighted sums of input features and adds a bias. I wrote out a small arithmetic example to understand the operation. **These numbers are illustrative, not GPT-2 checkpoint values or a replacement model architecture.**

Suppose one token has two input features, and a projection produces three outputs:

```
Input x = [2, 3]

Weight W = [[1, 0, -1],    shape (2, 3)
            [2, 1,  1]]

Bias b = [0.5, -0.5, 1]   shape (3,)
```

Each column of W supplies the weights for one output. Multiply the inputs by that column, sum the contributions, then add the corresponding bias:

```
output 1 = 2×1    + 3×2 + 0.5    = 8.5
output 2 = 2×0    + 3×1 + (-0.5) = 2.5
output 3 = 2×(-1) + 3×1 + 1      = 2

Output y = [8.5, 2.5, 2]
```

The compact expression y = x @ W + b describes these calculations. The @ means matrix multiplication; the bias is added element by element.

W is one learned array containing six numbers. The bias is another learned array containing three. Together they are **two parameter tensors containing nine scalar parameters**. The input and output are activations, not additional learned parameters.

GPT-2’s attention projection uses the same calculation at larger dimensions: 768 input features, a (768, 2304) weight matrix, and a (2304,) bias.

Why 2,304 outputs? Because 2304 = 3 × 768. The combined projection produces the **query, key and value** representations together, then splits them:

```
768 input features
        ↓ combined projection
2,304 output features
        ↓ split
Q: 768       K: 768       V: 768
```

Queries and keys determine attention scores between allowed positions; values supply the information combined according to those scores. The inspection shows where those representations come from, without deriving the full attention algorithm here.

Each representation is divided into twelve heads of width 64: 12 × 64 = 768. This reshaping does not create twelve copies of the parameter matrix.

One implementation detail mattered when reading the shapes: these GPT-2 projections use Hugging Face’s Conv1D class. Here it implements matrix multiplication plus bias, not a sliding convolution over token positions. It stores weights as (input features, output features). Standard PyTorch nn.Linear stores them in the opposite orientation. I could not interpret a shape safely without checking the module using it.

### Following attention into the feed-forward network

Back in the printed rows, attn.c_proj had a (768, 768) weight matrix and a (768,) bias. After attention combines information and merges the heads, this projection returns the result to the block's main feature stream.

Then came ln_2, a second LayerNorm, followed by two feed-forward projections:

```
mlp.c_fc.weight      (768, 3072)
mlp.c_proj.weight    (3072, 768)
```

**MLP** means multilayer perceptron; here it is the block’s feed-forward network. The first projection expands each token’s features from 768 to 3,072. A nonlinear activation function, **GeLU**, sits between the projections. The second contracts the result to 768.

The return to 768 features is important: a **residual connection** adds the earlier feature stream to the transformed result. The shapes must match for that addition.

Putting the first block together gave me a more useful view than the names alone:

This also exposed a limit of the parameter table: GeLU and residual addition do not have learned arrays, so they cannot be reconstructed merely by counting parameter rows. Dropout has no learned arrays either. Printing the module structure reveals more operations:

```
print(model.transformer.h[0])
```

A parameter list is an inventory of learned arrays, not the complete execution graph. Likewise, attn.c_proj and mlp.c_proj share a short name but are different modules with different parameters—their parent paths matter.

### The same pattern appeared from h.1 to h.11

After the twelve rows under h.0, the Python output repeated the pattern under h.1, then h.2, continuing through h.11:

```
transformer.h.0.ln_1.weight
... the remaining arrays for block 0 ...
transformer.h.1.ln_1.weight
... the remaining arrays for block 1 ...
...
transformer.h.11.ln_1.weight
... the remaining arrays for block 11 ...
```

That is where the twelve blocks became visible in the actual listing. Indexing starts at zero, so h.0 through h.11 gives twelve blocks.

**Why twelve?** It is an architecture choice for GPT-2 small, not a number calculated from the input prompt. The blocks are stacked sequentially: block 0’s output becomes block 1’s input, and so on. They repeat the structure, not the learned values.

```
Token + position embeddings
           ↓
        Block 0
           ↓
        Block 1
           ↓
          ...
           ↓
        Block 11
           ↓
Final normalisation → vocabulary scores
```

Having understood the first group, I did not need to read eleven near-identical groups line by line. The repeated shapes showed the model’s depth without requiring me to inspect every individual weight.

### At the end: final normalisation and a shared output head

After h.11, the listing ended with:

```
transformer.ln_f.weight    (768,)
transformer.ln_f.bias      (768,)
```

This is the final LayerNorm. Each position still has 768 features afterwards. The **language-model head**, lm_head, converts those features into 50,257 vocabulary scores, called **logits**. Softmax can turn logits into probabilities for selecting a token.

But why was there no separate lm_head.weight row?

GPT-2 **ties its output weights to the input token embeddings**. They reference the same parameter object. I checked it directly:

```
print(model.lm_head.weight is model.transformer.wte.weight)
# True
```

That one (50257, 768) matrix has two uses:

One learned matrix (50,257 × 768) can be used as Input embedding
(select a row by token ID) or as a Output projection (use final features to produce vocabulary scores)

For output, the final feature vectors are multiplied by the matrix’s transpose. The input lookup and output projection reuse the same values through different operations.

PyTorch’s default named_parameters() omits duplicate parameter objects. The array was already listed as transformer.wte.weight, so it did not appear again under the output head. The head exists; its weight is shared.

### Weight tying: one learned matrix, two different uses

The shared-weight check returned True, but I wanted to see what that meant in an actual prediction. I used the prompt **“The cat sat”** and followed the embedding table from reading the input to scoring its possible continuation.

### Reading the prompt: three known words, three selected rows

GPT-2 tokenises this particular prompt into three tokens. The leading spaces in the last two tokens are part of their vocabulary entries:

```
Text token       Token ID       Embedding-table row selected
"The"               464         E[464]
" cat"             3797         E[3797]
" sat"             3332         E[3332]
```

E is the token embedding matrix, model.transformer.wte.weight. Each selected row contains 768 learned feature values. At this stage, there is no question about which token to choose: the prompt already supplies the IDs. The lookup simply retrieves their vectors.

GPT-2 adds position information and processes those vectors through its twelve blocks and final normalisation. The resulting vector at the last position represents the processed prefix **“The cat sat”**, not merely the original embedding of " sat". Its job at the output is to help predict what comes next.

### Completing the sentence: the same table becomes the vocabulary scorer

Now consider plausible continuations:

```
The cat sat on ...
The cat sat in ...
The cat sat down ...
```

Those possible next tokens also have rows in the very same embedding table: " on" is row 319, " in" is row 287, and " down" is row 866. They did not need to occur in the prompt to be considered as outputs.

To score " on", GPT-2 takes the final 768-feature vector and calculates a **dot product** with row 319. A dot product multiplies matching feature values and sums all 768 products. It repeats that calculation for every vocabulary row:

```
Final vector for “The cat sat” · E[319] → score for “ on”
Final vector for “The cat sat” · E[287] → score for “ in”
Final vector for “The cat sat” · E[866] → score for “ down”
...and the other vocabulary entries
```

I measured these results on CPU in float32. The table shows rounded output logits and the probabilities obtained by applying softmax over **all 50,257 scores**, not just these five:

The negative scores are not negative probabilities. Logits are unnormalised scores; their differences determine the softmax probabilities. Here " on" has the largest score—it is the least negative—and would be selected by greedy decoding. Sampling could choose a different continuation. These are measured predictions, not a claim that GPT-2 always generates the same continuation under every setup.

This made the sharing concrete: **the table used to retrieve vectors for input tokens also supplies the rows used to score candidate output tokens**. We do not reuse only the three selected input rows; output scoring considers the entire vocabulary.

### Why the transpose appears

Writing every dot product separately would be cumbersome. Matrix multiplication performs them together:

```
Final prompt vector      Embedding table transposed      All next-token scores
   (1, 768)          @          (768, 50257)          →      (1, 50257)
```

The important point is that **the ****(1, 768) vector is not the embedding of ****" on"**. For the prompt “The cat sat,” it is the final representation at the " sat" position, after GPT-2 has processed that position using the preceding context. At this point, the next token has not been selected—we do not yet know whether it will be " on", " in" or something else. Multiplying this context-dependent vector by the full transposed embedding table produces (1, 50257): one row containing a separate score for every vocabulary token. The score for " on" is just one entry in that row. Only afterwards can greedy decoding select the highest-scoring token, or sampling select from the resulting probability distribution. If we multiplied by only " on"'s column, shape (768, 1), we would get just its single score, shape (1, 1)—but the output head evaluates all vocabulary columns together.

The expression is h @ E.T, where h is that final context-dependent feature vector and .T transposes E. Transposing makes each vocabulary row a column so that multiplication calculates one score per token. It does not create another independently learned matrix, and it does not reverse the input lookup.

The model is not recovering " sat" from its original embedding. The decoder has transformed the prompt into a context-dependent vector; output scoring uses that vector to predict the **next** token.

### Reproducing the check

This code can be run independently after installing PyTorch and Transformers. It uses the verified GPT-2 token IDs for this specific prompt, so tokenisation is not an additional dependency of the experiment:

```
import torch
from transformers import AutoModelForCausalLM
model = AutoModelForCausalLM.from_pretrained("gpt2").eval()
# GPT-2 token IDs for "The", " cat", " sat", respectively.
input_ids = torch.tensor([[464, 3797, 3332]])
with torch.no_grad():
    result = model(input_ids, output_hidden_states=True, use_cache=False)
    h = result.hidden_states[-1][0, -1]  # Last position, after final LayerNorm
    E = model.transformer.wte.weight
    manual_scores = h @ E.T
    model_scores = result.logits[0, -1]
    probabilities = model_scores.softmax(dim=-1)
print("Same parameter:", E is model.lm_head.weight)
print("Scores agree:", torch.allclose(
    manual_scores, model_scores, atol=1e-3, rtol=1e-5))
for token_id, label in [(319, " on"), (287, " in"), (866, " down")]:
    print(repr(label),
          "logit:", round(model_scores[token_id].item(), 4),
          "probability:", round(probabilities[token_id].item(), 4))
```

Both checks returned True. Minor numerical differences can occur because matrix kernels accumulate floating-point operations differently. The token IDs above are specific to GPT-2's vocabulary; other models may use different IDs.

### Why share the matrix?

Without tying, an output matrix of this shape would add another **38,597,376 learned numbers**, approximately **147.24 MiB in float32**. Sharing avoids that additional parameter allocation. It does not eliminate the output-scoring calculation or the memory used by its results.

During training, both uses contribute gradients to the same parameter: its role in representing input tokens and its role in scoring targets. Backpropagation combines those contributions, and the optimizer updates the shared matrix — not two independent matrices that must later be synchronised.

For me, that was a more useful interpretation of weight tying than merely noticing two equal shapes: **one learned vocabulary matrix connects how GPT-2 represents incoming tokens with how it scores possible continuations.** Other architectures may choose separate input and output weights.

### Now the totals had an explanation

Only after following the listing did I return to the totals. First I counted **arrays**, not the numbers inside them.

Each block had six parameterised operations with two learned arrays apiece:

The two twelves are a coincidence: twelve processing blocks, each containing twelve learned arrays in this implementation. A model with 24 blocks of the same structure would contain 24 × 12 = 288 arrays inside its blocks.

The full count now followed directly from the output:

```
Token embedding table                    1 array
Position embedding table                 1 array
12 blocks × 12 arrays                  144 arrays
Final LayerNorm scale + shift             2 arrays
                                       ───
                                       148 distinct parameter tensors
```

The tied output head adds no new distinct array. Allowing duplicate names makes the alias visible:

```
print(len(list(model.named_parameters())))
# 148
```

```
print(len(list(model.named_parameters(remove_duplicate=False))))
# 149
```

Next I counted the **scalar parameters inside** those arrays. For example, the combined Q/K/V weight and bias contribute 768 × 2304 + 2304 = 1,771,776 numbers. Applying that arithmetic to the printed shapes gives:

```
One block:
  Two LayerNorms: 2 × (768 + 768)                3,072
  QKV projection: 768 × 2304 + 2304          1,771,776
  Attention output: 768 × 768 + 768           590,592
  MLP expansion: 768 × 3072 + 3072           2,362,368
  MLP contraction: 3072 × 768 + 768          2,360,064
                                           ---------
                                           7,087,872
```

```
Whole model:
  Token embeddings                        38,597,376
  Position embeddings                     786,432
  Twelve blocks: 12 × 7,087,872           85,054,464
  Final LayerNorm                         1,536
                                          -----------
                                          124,439,808
```

So 148 arrays contain 124,439,808 learned numbers. There is no contradiction between the two counts.

Each float32 value occupies four bytes, giving 124,439,808 × 4 = 497,759,232 bytes of numeric parameter data: approximately **497.76 MB** or **474.70 MiB**. MB divides by 1,000,000; MiB divides by 1,048,576.

That is not total process memory. It excludes working activations, any KV cache retained during generation, non-parameter buffers and runtime overhead. Halving the bytes per parameter would halve this particular storage term; it would not, by itself, prove faster inference on my hardware.

### What this inspection changed for me

The output became manageable when I stopped treating it as a flat list. I could follow the embeddings, understand one block, recognise its repetition, and then account for the final normalisation and shared output weights.

I did not need to read 124 million values or memorise every abbreviation. I needed to connect the parameter paths to the computations using them.

This was not an explanation of every transformer operation, nor a performance experiment. It gave me something more specific: a concrete map between a loaded GPT-2 model and its architecture and a way to verify the headline numbers rather than just repeat them.

Thanks for reading, about me:

- mailtoarshad97@gmail.com
- https://www.linkedin.com/in/arshad404/

[GPT-2 Architecture Inspection: Parameter Tensors, Decoder Blocks, and Weight Tying](https://blog.stackademic.com/gpt-2-architecture-inspection-parameter-tensors-decoder-blocks-and-weight-tying-f0fdcc06383f) was originally published in [Stackademic](https://blog.stackademic.com) on Medium, where people are continuing the conversation by highlighting and responding to this story.
