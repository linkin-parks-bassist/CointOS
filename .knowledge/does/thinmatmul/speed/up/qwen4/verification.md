---
status: green
revised_at: "2026-12-18T07:07:28+00:00"
---

Example 2.1 has no measured verification speedup. Conventional grouped dot products have a promising offline optimisation in thinmatmul fac45da. Each lane processes two complete Q4_K groups per 2048-wide gate/up row. hip/moe.txt measures 0.83–4.64% lower median time versus native through down projection for real block 1 weights and independent or correlated synthetic two- and three-token batches. The experimental path won 46 of 48 paired rounds. Expert outputs differed by up to 0.0121% relative L2 after hidden quantisation. The full offline engine stalled before readiness under memory pressure alongside production. Token equality and end-to-end performance remain unverified. Production is unchanged.

 The direct Q4_K experiment in thinmatmul 1e3de51 hip/affine.txt preserves independent scales and offsets. Example 2.1 on groups of 32 plus the stored Q8_1 sum takes 33.35 µs per projection. Handling the offset separately takes 22.64 µs versus native 5.75 µs. Both expand coefficients in FP32 registers and use 528 extra bytes of precomputed corrections per row. The faster variant differs from native by 1.93e-6 relative L2. All three give 0.543% error versus floating inputs with decoded Q4_K weights.

 The packed Example 2.1 kernels in thinmatmul commit 83e735d were slower than conventional packed products at equal precision on Strix Halo. hip/int4.txt gives medians of 4.73 versus 4.13 µs per shared up projection, hip/int7.txt gives 8.97 versus 7.67. Both methods produced identical values within each precision. Relative L2 error against decoded GGUF weights with unquantised synthetic inputs was 23.47% and 3.17% respectively. Native quant_q4_matvec_shared with Q8_1 took 5.67 and 5.78 µs with 0.54% error. The packed tests exclude permutation and packing costs. The FP32 test in hip/final.log gave 125.85 µs versus 60.44 µs paired.

The tests use 40 real 512×2048 shared up matrices with two synthetic vectors per layer. No full inference gain is established. In qwen4-moe-dispatch f303f3f native/engine.cpp selects batch_moe_joint for eligible two- and three-token batches. In native/batch_moe.hip, joint_rows groups all shared-expert tokens and joint_row indexes the same weight block across grouped slots. The live path can fuse gate and up. Physical load reuse depends on generated instructions.
