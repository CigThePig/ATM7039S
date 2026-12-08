import Init.Data.BitVec.Lemmas

set_option autoImplicit false
set_option warningAsError true
set_option maxHeartbeats 200000

namespace Dpad

def enableInput (word mask : BitVec 32) : BitVec 32 := word ||| mask
def disableOutput (word mask : BitVec 32) : BitVec 32 := word &&& ~~~mask

theorem enableInput_contract (word mask : BitVec 32) :
    (enableInput word mask &&& ~~~mask = word &&& ~~~mask) ∧
    (enableInput word mask &&& mask = mask) := by
  constructor <;> apply BitVec.eq_of_getLsbD_eq <;> intro i hi <;>
    cases hw : word[i] <;> cases hm : mask[i] <;>
    simp [enableInput, hi, hw, hm]

theorem disableOutput_contract (word mask : BitVec 32) :
    (disableOutput word mask &&& ~~~mask = word &&& ~~~mask) ∧
    (disableOutput word mask &&& mask = 0) := by
  constructor <;> apply BitVec.eq_of_getLsbD_eq <;> intro i hi <;>
    cases hw : word[i] <;> cases hm : mask[i] <;>
    simp [disableOutput, hi, hw, hm]

-- An identity update satisfies only the preservation clause.
theorem weakenedContractAllowsNoOp (word mask : BitVec 32) :
    word &&& ~~~mask = word &&& ~~~mask := rfl

-- A concrete faulty update demonstrates satisfiable input and a distinguishing bit.
example : (0x40000040 : BitVec 32) &&& 0x00400000 ≠ 0x00400000 := by decide
example : enableInput 0x40000040 0x00400000 = 0x40400040 := by decide

#print axioms enableInput_contract
#print axioms disableOutput_contract
#print axioms weakenedContractAllowsNoOp

end Dpad
