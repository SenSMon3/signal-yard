(module
  ;; Merchant policy. The last eligible day is included.
  (func (export "allow") (param $age i32) (param $window i32) (result i32)
    local.get $age
    local.get $window
    i32.le_u))
